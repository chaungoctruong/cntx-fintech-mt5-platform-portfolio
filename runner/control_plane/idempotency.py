from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any


log = logging.getLogger("runner.control_plane.idempotency")


def _path_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


class FileBackedIdempotencyStore:
    _REPLACE_RETRY_DELAYS_SEC = (0.01, 0.05, 0.1, 0.25, 0.5)

    def __init__(self, base_dir: Path, namespace: str) -> None:
        self._namespace = str(namespace).strip() or "default"
        self._base_dir = base_dir.resolve() / self._namespace
        self._base_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, key: str) -> Path:
        safe = "".join(ch for ch in str(key or "").strip() if ch.isalnum() or ch in ("-", "_"))
        if not safe:
            raise ValueError("idempotency key is required")
        return self._base_dir / f"{safe}.json"

    def _read_locked(self, path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    @staticmethod
    def _temp_path(path: Path) -> Path:
        return path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")

    @staticmethod
    def _is_retryable_replace_error(exc: OSError) -> bool:
        if isinstance(exc, PermissionError):
            return True
        return getattr(exc, "winerror", None) in {5, 32} or getattr(exc, "errno", None) == 13

    def _replace_path(self, source: Path, target: Path) -> None:
        os.replace(str(source), str(target))

    def _write_locked(self, key: str, path: Path, record: dict[str, Any]) -> dict[str, Any]:
        serialized = json.dumps(record, ensure_ascii=False, indent=2)
        delays = self._REPLACE_RETRY_DELAYS_SEC
        for attempt in range(len(delays) + 1):
            tmp = self._temp_path(path)
            try:
                with tmp.open("w", encoding="utf-8") as handle:
                    handle.write(serialized)
                    handle.flush()
                    os.fsync(handle.fileno())
                log.debug(
                    "idempotency_rename_start namespace=%s key=%s attempt=%s tmp=%s path=%s",
                    self._namespace,
                    key,
                    attempt + 1,
                    tmp,
                    path,
                )
                self._replace_path(tmp, path)
                log.debug(
                    "idempotency_rename_success namespace=%s key=%s attempt=%s path=%s",
                    self._namespace,
                    key,
                    attempt + 1,
                    path,
                )
                return dict(record)
            except OSError as exc:
                if not self._is_retryable_replace_error(exc) or attempt >= len(delays):
                    log.warning(
                        "idempotency_rename_failed namespace=%s key=%s attempt=%s path=%s err=%s",
                        self._namespace,
                        key,
                        attempt + 1,
                        path,
                        exc,
                    )
                    raise
                log.warning(
                    "idempotency_rename_retry namespace=%s key=%s attempt=%s path=%s err=%s",
                    self._namespace,
                    key,
                    attempt + 1,
                    path,
                    exc,
                )
                time.sleep(delays[attempt])
            finally:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except Exception:
                    pass

    def get(self, key: str) -> dict[str, Any] | None:
        path = self._path(key)
        with self._lock:
            return self._read_locked(path)

    def put(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        record = dict(payload or {})
        record.setdefault("updated_at", time.time())
        path = self._path(key)
        with self._lock:
            return self._write_locked(key, path, record)

    def delete(self, key: str) -> bool:
        path = self._path(key)
        with self._lock:
            try:
                path.unlink()
                return True
            except FileNotFoundError:
                return False

    def prune(
        self,
        *,
        max_age_sec: float | None = None,
        max_records: int | None = None,
        published_only: bool = True,
        now: float | None = None,
        scan_limit: int = 5000,
    ) -> int:
        now = time.time() if now is None else float(now)
        with self._lock:
            paths = list(self._base_dir.glob("*.json"))
            paths.sort(key=_path_mtime)
            scan_limit = max(100, int(scan_limit or 5000))
            scanned_all = len(paths) <= scan_limit
            eligible: list[tuple[float, Path]] = []
            delete_paths: set[Path] = set()
            for path in paths[:scan_limit]:
                if len(eligible) >= scan_limit:
                    break
                record = self._read_locked(path)
                if record is None:
                    continue
                if published_only and not bool(record.get("published")):
                    continue
                try:
                    raw_updated_at = record.get("updated_at")
                    if raw_updated_at in (None, ""):
                        updated_at = float(path.stat().st_mtime or 0.0)
                    else:
                        updated_at = float(raw_updated_at)
                except Exception:
                    updated_at = _path_mtime(path)
                eligible.append((updated_at, path))
                if max_age_sec is not None and max_age_sec > 0:
                    if updated_at < now - float(max_age_sec):
                        delete_paths.add(path)

            if max_records is not None and int(max_records) > 0:
                if scanned_all:
                    excess = max(0, len(eligible) - int(max_records))
                else:
                    excess = max(0, len(paths) - int(max_records))
                for _updated_at, path in eligible:
                    if excess <= 0 or len(delete_paths) >= scan_limit:
                        break
                    if path in delete_paths:
                        continue
                    delete_paths.add(path)
                    excess -= 1

            deleted = 0
            for path in delete_paths:
                try:
                    path.unlink()
                    deleted += 1
                except FileNotFoundError:
                    pass
                except Exception as exc:
                    log.debug("idempotency_prune_delete_failed namespace=%s path=%s err=%s", self._namespace, path, exc)
            return deleted

    def merge(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        path = self._path(key)
        changes = dict(payload or {})
        with self._lock:
            record = dict(self._read_locked(path) or {})
            record.update(changes)
            record["updated_at"] = changes.get("updated_at", time.time())
            return self._write_locked(key, path, record)

    def seen(self, key: str) -> bool:
        with self._lock:
            return self._path(key).is_file()

    def iter_records(self, *, newest_first: bool = False, limit: int | None = None) -> list[tuple[str, dict[str, Any]]]:
        items: list[tuple[str, dict[str, Any]]] = []
        with self._lock:
            paths = list(self._base_dir.glob("*.json"))
        if newest_first:
            paths.sort(key=_path_mtime, reverse=True)
        else:
            paths.sort()
        if limit is not None:
            paths = paths[: max(0, int(limit))]
        for path in paths:
            record = self._read_locked(path)
            if record is None:
                continue
            items.append((path.stem, record))
        return items
