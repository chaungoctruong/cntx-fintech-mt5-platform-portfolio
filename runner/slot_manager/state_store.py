from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from runner.models.slot_contract import slot_storage_id
from runner.models.slot_runtime import RunnerProfileClass, SlotRuntimeRecord, SlotState


class SlotStateStore:
    def __init__(self, base_dir: Path, runner_id: str, runner_profile: str) -> None:
        self._base_dir = base_dir.resolve()
        self._base_dir.mkdir(parents=True, exist_ok=True)
        self._runner_id = runner_id
        self._runner_profile = runner_profile

    def _slot_path(self, slot_id: str) -> Path:
        return self._base_dir / f"{slot_storage_id(slot_id)}.json"

    def save(self, record: SlotRuntimeRecord) -> None:
        path = self._slot_path(record.slot_id)
        payload = json.dumps(record.to_dict(), ensure_ascii=False, indent=2)
        last_error: PermissionError | None = None
        for attempt in range(5):
            tmp = path.with_name(
                f"{path.stem}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.{attempt}.tmp"
            )
            try:
                tmp.write_text(payload, encoding="utf-8")
                tmp.replace(path)
                return
            except PermissionError as exc:
                last_error = exc
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                time.sleep(0.05 * (attempt + 1))
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                raise
        if last_error is not None:
            raise last_error

    def load(self, slot_id: str) -> SlotRuntimeRecord | None:
        path = self._slot_path(slot_id)
        if not path.is_file():
            return None
        return SlotRuntimeRecord.from_dict(json.loads(path.read_text(encoding="utf-8-sig")))

    def load_all(self, max_slots: int) -> dict[str, SlotRuntimeRecord]:
        records: dict[str, SlotRuntimeRecord] = {}
        for idx in range(1, max_slots + 1):
            slot_id = f"slot_{idx:02d}"
            record = self.load(slot_id)
            if record is None:
                record = SlotRuntimeRecord(
                    slot_id=slot_id,
                    runner_id=self._runner_id,
                    runner_profile=self._runner_profile or RunnerProfileClass.NORMAL,
                    state=SlotState.EMPTY,
                )
                self.save(record)
            records[slot_id] = record
        return records

    def iter_records(self) -> list[SlotRuntimeRecord]:
        out: list[SlotRuntimeRecord] = []
        for path in sorted(self._base_dir.glob("slot_*.json")):
            try:
                out.append(SlotRuntimeRecord.from_dict(json.loads(path.read_text(encoding="utf-8-sig"))))
            except Exception:
                continue
        return out
