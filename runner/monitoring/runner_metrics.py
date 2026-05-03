from __future__ import annotations

import json
import math
import os
import time
from heapq import nlargest
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover - exercised on hosts without psutil
    psutil = None


TERMINAL_PROCESS_NAME = "terminal64.exe"
TERMINAL_STATES = {"completed", "failed", "acknowledged", "rejected", "done"}
DEFAULT_EVENT_METRICS_SCAN_LIMIT = 250
MAX_EVENT_METRICS_SCAN_LIMIT = 5000
DEFAULT_EVENT_METRICS_CACHE_TTL_SEC = 30.0
_EVENT_RETRY_CACHE: dict[str, tuple[float, dict[str, Any], float | None]] = {}


def default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _read_json(path: Path) -> dict[str, Any]:
    try:
        if not path.is_file():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _json_files(path: Path) -> list[Path]:
    try:
        if not path.is_dir():
            return []
        return sorted(item for item in path.glob("*.json") if item.is_file())
    except Exception:
        return []


def _event_metrics_scan_limit(limit: int | None = None) -> int:
    raw = limit if limit is not None else os.getenv("RUNNER_METRICS_EVENT_SCAN_LIMIT", "")
    try:
        value = int(raw)
    except Exception:
        value = DEFAULT_EVENT_METRICS_SCAN_LIMIT
    return max(1, min(int(value), MAX_EVENT_METRICS_SCAN_LIMIT))


def _event_metrics_cache_ttl_sec() -> float:
    try:
        return max(0.0, float(os.getenv("RUNNER_METRICS_EVENT_CACHE_TTL_SEC", "") or DEFAULT_EVENT_METRICS_CACHE_TTL_SEC))
    except Exception:
        return DEFAULT_EVENT_METRICS_CACHE_TTL_SEC


def _json_files_recent(path: Path, *, limit: int | None = None) -> tuple[list[Path], int, bool]:
    try:
        if not path.is_dir():
            return [], 0, False
        bounded = _event_metrics_scan_limit(limit)
        entries: list[tuple[float, str, Path]] = []
        total = 0
        for item in path.glob("*.json"):
            if not item.is_file():
                continue
            total += 1
            try:
                mtime = item.stat().st_mtime
            except Exception:
                mtime = 0.0
            entries.append((mtime, item.name, item))
        selected_entries = nlargest(bounded, entries)
        selected = [item for _, _, item in selected_entries]
        return selected, total, total > len(selected)
    except Exception:
        return [], 0, False


def _count_json_files(path: Path) -> int:
    return len(_json_files(path))


def _safe_float(value: Any) -> float | None:
    try:
        result = float(value)
    except Exception:
        return None
    if math.isfinite(result):
        return result
    return None


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _round_ms(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 3)


def _round_mb(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 3)


def _union_strings(*items: Any) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, (list, tuple, set)):
            iterable = item
        elif item in (None, ""):
            iterable = []
        else:
            iterable = [item]
        for raw in iterable:
            value = str(raw or "").strip()
            if not value or value in seen:
                continue
            seen.add(value)
            values.append(value)
    return values


def _slot_storage_id(raw: Any) -> str:
    text = str(raw or "").strip().lower().replace("-", "_")
    if not text:
        return ""
    if text.startswith("slot_"):
        suffix = text[5:]
    elif text.startswith("slot"):
        suffix = text[4:]
    else:
        suffix = text
    digits = "".join(ch for ch in suffix if ch.isdigit())
    if digits:
        return f"slot_{int(digits):02d}"
    return text


def _slot_id_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    elif isinstance(value, str) and value.strip():
        raw_items = [part.strip() for part in value.split(",")]
    else:
        raw_items = []
    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        slot_id = _slot_storage_id(raw)
        if not slot_id or slot_id in seen:
            continue
        seen.add(slot_id)
        result.append(slot_id)
    return result


def _configured_slots_from_count(value: Any) -> list[str]:
    try:
        count = int(value)
    except Exception:
        return []
    if count <= 0:
        return []
    return [f"slot_{idx:02d}" for idx in range(1, count + 1)]


def _effective_slot_ids(warm_pool_report: dict[str, Any], warm_guard_status: dict[str, Any]) -> list[str]:
    candidates = (
        warm_guard_status.get("selected_slots"),
        warm_guard_status.get("requested_slot_ids"),
        warm_pool_report.get("selected_slots"),
        warm_pool_report.get("requested_slot_ids"),
        warm_guard_status.get("requested_slots"),
        warm_pool_report.get("requested_slots"),
    )
    for candidate in candidates:
        slot_ids = _slot_id_list(candidate)
        if slot_ids:
            return slot_ids
    for candidate in (warm_guard_status.get("requested_slots"), warm_pool_report.get("requested_slots")):
        slot_ids = _configured_slots_from_count(candidate)
        if slot_ids:
            return slot_ids
    return []


def _running_selected_slots(report: dict[str, Any], selected_slots: set[str]) -> int | None:
    slots = report.get("slots")
    if not isinstance(slots, list) or not selected_slots:
        return None
    running = 0
    observed = False
    for item in slots:
        if not isinstance(item, dict):
            continue
        slot_id = _slot_storage_id(item.get("slot_id"))
        if slot_id not in selected_slots:
            continue
        observed = True
        if bool(item.get("running")):
            running += 1
    return running if observed else None


def _load_warm_reports(project_root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    logs_dir = project_root / "logs"
    return (
        _read_json(logs_dir / "warm_pool_report.json"),
        _read_json(logs_dir / "warm_slot_guard_status.json"),
    )


def _slot_registry_snapshot(slot_registry_dir: Path, effective_slot_ids: set[str] | None = None) -> dict[str, Any]:
    counts = {
        "ready_slots": 0,
        "active_slots": 0,
        "verifying_slots": 0,
        "degraded_slots": 0,
        "broken_slots": 0,
        "registry_ready_slots_total": 0,
        "registry_active_slots_total": 0,
        "registry_verifying_slots_total": 0,
        "registry_degraded_slots_total": 0,
        "registry_broken_slots_total": 0,
    }
    runner_id = ""
    mt5_recovery_count_1h = 0
    observed_recovery_source = False
    cutoff = time.time() - 3600.0

    for path in _json_files(slot_registry_dir):
        payload = _read_json(path)
        slot_id = _slot_storage_id(payload.get("slot_id") or path.stem)
        state = str(payload.get("state") or "").strip().upper()
        if state == "READY":
            counts["registry_ready_slots_total"] += 1
        elif state == "ACTIVE":
            counts["registry_active_slots_total"] += 1
        elif state == "VERIFYING":
            counts["registry_verifying_slots_total"] += 1
        elif state == "DEGRADED":
            counts["registry_degraded_slots_total"] += 1
        elif state == "BROKEN":
            counts["registry_broken_slots_total"] += 1

        if not effective_slot_ids or slot_id in effective_slot_ids:
            if state == "READY":
                counts["ready_slots"] += 1
            elif state == "ACTIVE":
                counts["active_slots"] += 1
            elif state == "VERIFYING":
                counts["verifying_slots"] += 1
            elif state == "DEGRADED":
                counts["degraded_slots"] += 1
            elif state == "BROKEN":
                counts["broken_slots"] += 1

        if not runner_id:
            runner_id = str(payload.get("runner_id") or "").strip()

        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        for key in ("mt5_recovery_last_attempt_at", "mt5_recovery_last_recovered_at", "mt5_recovery_last_failed_at"):
            value = _safe_float(metadata.get(key))
            if value is None:
                continue
            observed_recovery_source = True
            if value >= cutoff:
                mt5_recovery_count_1h += 1

    return {
        **counts,
        "runner_id": runner_id,
        "mt5_recovery_count_1h": mt5_recovery_count_1h if observed_recovery_source else None,
    }


def _process_cmdline_text(proc: Any) -> str:
    try:
        cmdline = proc.info.get("cmdline") or []
    except Exception:
        return ""
    if isinstance(cmdline, str):
        return cmdline
    return " ".join(str(part) for part in cmdline)


def _process_exe_text(proc: Any) -> str:
    try:
        return str(proc.info.get("exe") or "")
    except Exception:
        return ""


def _is_under(path: str, roots: list[Path]) -> bool:
    if not path:
        return False
    try:
        resolved = Path(path).resolve()
    except Exception:
        return False
    lowered = str(resolved).lower()
    for root in roots:
        prefix = str(root).lower()
        if lowered == prefix or lowered.startswith(prefix + "\\"):
            return True
    return False


def _private_bytes(memory_info: Any) -> int:
    for attr in ("private", "private_bytes", "uss"):
        try:
            value = getattr(memory_info, attr)
        except Exception:
            continue
        try:
            return int(value)
        except Exception:
            continue
    return 0


def _process_snapshot(project_root: Path) -> dict[str, Any]:
    result: dict[str, Any] = {
        "node_control_pid": None,
        "warm_guard_pid": None,
        "terminal_count": 0,
        "terminal_rss_mb": None,
        "terminal_private_mb": None,
    }
    if psutil is None:
        return result

    slot_roots = [
        (project_root / "engineer" / "slots").resolve(),
    ]
    env_instances = str(os.getenv("MT5_INSTANCES_DIR") or "").strip()
    if env_instances:
        try:
            slot_roots.append(Path(env_instances).resolve())
        except Exception:
            pass

    terminal_count = 0
    total_rss = 0
    total_private = 0

    for proc in psutil.process_iter(attrs=["pid", "name", "exe", "cmdline"]):
        try:
            pid = int(proc.info.get("pid") or 0)
            name = str(proc.info.get("name") or "").lower()
            exe = _process_exe_text(proc)
            cmdline = _process_cmdline_text(proc).lower()
        except Exception:
            continue

        if result["node_control_pid"] is None and (
            "runner.services.node_control" in cmdline or "runner\\services\\node_control.py" in cmdline
        ):
            result["node_control_pid"] = pid
        if result["warm_guard_pid"] is None and (
            "runner.app.warm_slot_guard" in cmdline or "warm_slot_guard.py" in cmdline
        ):
            result["warm_guard_pid"] = pid

        if name != TERMINAL_PROCESS_NAME or not _is_under(exe, slot_roots):
            continue
        terminal_count += 1
        try:
            memory = proc.memory_info()
        except Exception:
            continue
        total_rss += int(getattr(memory, "rss", 0) or 0)
        total_private += _private_bytes(memory)

    result["terminal_count"] = terminal_count
    result["terminal_rss_mb"] = round(total_rss / 1048576.0, 3) if terminal_count else None
    result["terminal_private_mb"] = round(total_private / 1048576.0, 3) if terminal_count and total_private else None
    return result


def _pending_verification_count(verifications_dir: Path, interactive_requests_dir: Path) -> int:
    pending = _count_json_files(interactive_requests_dir)
    for path in _json_files(verifications_dir):
        payload = _read_json(path)
        status = str(payload.get("status") or "").strip().lower()
        completed = bool(payload.get("completed"))
        callback_pending = bool(payload.get("callback_pending"))
        if callback_pending or (not completed and status not in TERMINAL_STATES):
            pending += 1
    return pending


def _pending_command_count(commands_dir: Path) -> int:
    pending = 0
    for path in _json_files(commands_dir):
        payload = _read_json(path)
        status = str(payload.get("status") or "").strip().lower()
        if status and status in TERMINAL_STATES:
            continue
        pending += 1
    return pending


def _event_retry_snapshot(events_dir: Path, now: float) -> dict[str, Any]:
    cache_key = str(events_dir.resolve())
    cache_ttl = _event_metrics_cache_ttl_sec()
    if cache_ttl > 0:
        cached = _EVENT_RETRY_CACHE.get(cache_key)
        if cached is not None:
            cached_at, cached_payload, cached_heartbeat_at = cached
            if now - cached_at <= cache_ttl:
                payload = dict(cached_payload)
                payload["last_heartbeat_age_sec"] = (
                    round(max(0.0, now - cached_heartbeat_at), 3)
                    if cached_heartbeat_at is not None
                    else None
                )
                payload["event_retry_cache_hit"] = True
                payload["event_retry_cache_ttl_sec"] = cache_ttl
                return payload

    pending = 0
    latest_heartbeat_at: float | None = None
    files, total_files, truncated = _json_files_recent(events_dir)
    for path in files:
        payload = _read_json(path)
        if not bool(payload.get("published")):
            pending += 1
        event_type = str(payload.get("event_type") or "").strip().upper()
        if not event_type:
            nested = payload.get("event") if isinstance(payload.get("event"), dict) else {}
            event_type = str(nested.get("event_type") or "").strip().upper()
        if event_type != "HEARTBEAT":
            continue
        observed_at = (
            _safe_float(payload.get("published_at"))
            or _safe_float(payload.get("updated_at"))
            or _safe_float(payload.get("created_at"))
        )
        if observed_at is not None and (latest_heartbeat_at is None or observed_at > latest_heartbeat_at):
            latest_heartbeat_at = observed_at

    payload = {
        "event_retry_pending": pending,
        "event_retry_files_scanned": len(files),
        "event_retry_total_files": total_files,
        "event_retry_scan_truncated": truncated,
        "last_heartbeat_age_sec": round(max(0.0, now - latest_heartbeat_at), 3)
        if latest_heartbeat_at is not None
        else None,
        "event_retry_cache_hit": False,
        "event_retry_cache_ttl_sec": cache_ttl,
    }
    if cache_ttl > 0:
        _EVENT_RETRY_CACHE[cache_key] = (now, dict(payload), latest_heartbeat_at)
    return payload


def _verification_latency_snapshot(verifications_dir: Path, *, max_reports: int = 200) -> dict[str, Any]:
    latencies: list[float] = []
    files = sorted(_json_files(verifications_dir), key=lambda item: item.stat().st_mtime, reverse=True)[:max_reports]
    for path in files:
        payload = _read_json(path)
        received_at = _safe_float(payload.get("received_at"))
        finished_at = _safe_float(payload.get("callback_started_at")) or _safe_float(payload.get("completed_at"))
        if received_at is None or finished_at is None or finished_at < received_at:
            continue
        latencies.append((finished_at - received_at) * 1000.0)

    if not latencies:
        return {"verification_latency_p50_ms": None, "verification_latency_p95_ms": None}
    latencies.sort()
    p50 = latencies[len(latencies) // 2] if len(latencies) % 2 else (latencies[len(latencies) // 2 - 1] + latencies[len(latencies) // 2]) / 2.0
    p95_index = max(0, min(len(latencies) - 1, math.ceil(len(latencies) * 0.95) - 1))
    return {
        "verification_latency_p50_ms": _round_ms(p50),
        "verification_latency_p95_ms": _round_ms(latencies[p95_index]),
    }


def _slot_summary_fallback(slot_summary: dict[str, Any] | None, key: str) -> int | None:
    if not isinstance(slot_summary, dict):
        return None
    candidates = {
        "ready_slots": "slots_ready",
        "active_slots": "slots_active",
        "degraded_slots": "slots_degraded",
        "broken_slots": "slots_broken",
    }
    source_key = candidates.get(key, key)
    if source_key not in slot_summary:
        return None
    return _safe_int(slot_summary.get(source_key), default=0)


def collect_runner_metrics(
    project_root: str | Path | None = None,
    *,
    slot_summary: dict[str, Any] | None = None,
    timestamp: float | None = None,
) -> dict[str, Any]:
    root = Path(project_root).resolve() if project_root else default_project_root().resolve()
    now = float(timestamp if timestamp is not None else time.time())
    storage_dir = root / "runner" / "app" / "storage"
    control_plane_dir = storage_dir / "control_plane"
    warm_pool_report, warm_guard_status = _load_warm_reports(root)
    effective_slot_ids = _effective_slot_ids(warm_pool_report, warm_guard_status)
    effective_slot_set = set(effective_slot_ids)
    slot_snapshot = _slot_registry_snapshot(
        storage_dir / "slot_registry",
        effective_slot_ids=effective_slot_set or None,
    )
    process_snapshot = _process_snapshot(root)
    event_snapshot = _event_retry_snapshot(control_plane_dir / "events", now)
    latency_snapshot = _verification_latency_snapshot(control_plane_dir / "verifications")

    runner_id = (
        str(warm_pool_report.get("runner_id") or "").strip()
        or str(warm_guard_status.get("runner_id") or "").strip()
        or str(slot_snapshot.get("runner_id") or "").strip()
        or str(os.getenv("NODE_ID") or "").strip()
        or "unknown"
    )
    terminal_count = int(process_snapshot.get("terminal_count") or 0)
    if terminal_count <= 0:
        terminal_count = _safe_int(warm_pool_report.get("running_slots") or warm_guard_status.get("running_slots"), 0)
    configured_slots = len(effective_slot_ids)
    if configured_slots <= 0:
        configured_slots = _safe_int(warm_pool_report.get("requested_slots") or warm_guard_status.get("requested_slots"), 0)

    running_slots = (
        _running_selected_slots(warm_pool_report, effective_slot_set)
        if effective_slot_set
        else None
    )
    if running_slots is None and effective_slot_set:
        running_slots = _running_selected_slots(warm_guard_status, effective_slot_set)
    if running_slots is None:
        running_slots = _safe_int(warm_pool_report.get("running_slots") or warm_guard_status.get("running_slots"), terminal_count)

    total_rss_mb = (
        _safe_float(warm_pool_report.get("total_rss_mb"))
        or _safe_float(warm_guard_status.get("total_rss_mb"))
        or _safe_float(process_snapshot.get("terminal_rss_mb"))
    )
    total_private_mb = (
        _safe_float(warm_pool_report.get("total_private_mb"))
        or _safe_float(warm_guard_status.get("total_private_mb"))
        or _safe_float(process_snapshot.get("terminal_private_mb"))
    )
    avg_rss_mb_per_slot = _safe_float(warm_pool_report.get("average_rss_mb"))
    if avg_rss_mb_per_slot is None and total_rss_mb is not None and terminal_count:
        avg_rss_mb_per_slot = total_rss_mb / float(terminal_count)

    payload: dict[str, Any] = {
        "runner_id": runner_id,
        "timestamp": now,
        "node_control_pid": process_snapshot.get("node_control_pid"),
        "warm_guard_pid": warm_guard_status.get("guard_pid") or process_snapshot.get("warm_guard_pid"),
        "terminal_count": terminal_count,
        "configured_slots": configured_slots,
        "selected_slots_count": configured_slots,
        "running_slots": int(running_slots),
        "ready_slots": _safe_int(slot_snapshot.get("ready_slots"), _slot_summary_fallback(slot_summary, "ready_slots") or 0),
        "active_slots": _safe_int(slot_snapshot.get("active_slots"), _slot_summary_fallback(slot_summary, "active_slots") or 0),
        "verifying_slots": _safe_int(slot_snapshot.get("verifying_slots"), 0),
        "degraded_slots": _safe_int(slot_snapshot.get("degraded_slots"), _slot_summary_fallback(slot_summary, "degraded_slots") or 0),
        "broken_slots": _safe_int(slot_snapshot.get("broken_slots"), _slot_summary_fallback(slot_summary, "broken_slots") or 0),
        "registry_ready_slots_total": _safe_int(slot_snapshot.get("registry_ready_slots_total"), 0),
        "registry_active_slots_total": _safe_int(slot_snapshot.get("registry_active_slots_total"), 0),
        "registry_verifying_slots_total": _safe_int(slot_snapshot.get("registry_verifying_slots_total"), 0),
        "registry_degraded_slots_total": _safe_int(slot_snapshot.get("registry_degraded_slots_total"), 0),
        "registry_broken_slots_total": _safe_int(slot_snapshot.get("registry_broken_slots_total"), 0),
        "missing_slots": _union_strings(warm_pool_report.get("missing_slots"), warm_guard_status.get("missing_slots")),
        "out_of_policy_slots": _union_strings(warm_pool_report.get("out_of_policy_slots"), warm_guard_status.get("out_of_policy_slots")),
        "active_jobs": _count_json_files(storage_dir / "active_jobs"),
        "pending_jobs": _count_json_files(storage_dir / "pending_jobs"),
        "pending_verification_requests": _pending_verification_count(
            control_plane_dir / "verifications",
            storage_dir / "interactive_verification_requests",
        ),
        "pending_commands": _pending_command_count(control_plane_dir / "commands"),
        "event_retry_pending": event_snapshot["event_retry_pending"],
        "event_retry_files_scanned": event_snapshot["event_retry_files_scanned"],
        "event_retry_total_files": event_snapshot["event_retry_total_files"],
        "event_retry_scan_truncated": event_snapshot["event_retry_scan_truncated"],
        "event_retry_cache_hit": event_snapshot.get("event_retry_cache_hit"),
        "event_retry_cache_ttl_sec": event_snapshot.get("event_retry_cache_ttl_sec"),
        "last_heartbeat_age_sec": event_snapshot["last_heartbeat_age_sec"],
        "total_rss_mb": _round_mb(total_rss_mb),
        "total_private_mb": _round_mb(total_private_mb),
        "avg_rss_mb_per_slot": _round_mb(avg_rss_mb_per_slot),
        "mt5_recovery_count_1h": slot_snapshot.get("mt5_recovery_count_1h"),
        "verification_latency_p50_ms": latency_snapshot["verification_latency_p50_ms"],
        "verification_latency_p95_ms": latency_snapshot["verification_latency_p95_ms"],
        "runtime_snapshots": _count_json_files(storage_dir / "runtime_snapshots"),
    }
    if isinstance(slot_summary, dict):
        for key in (
            "slot_inventory",
            "slots_registered",
            "slots_start_eligible",
            "slots_ipc_ready",
            "scale_vps",
            "accepting_new_accounts",
            "shift_to_other_vps",
            "sticky_reuse_only",
        ):
            if key in slot_summary:
                payload[key] = slot_summary[key]
        if "mt5_recovery" in slot_summary:
            payload["mt5_recovery"] = slot_summary["mt5_recovery"]
    return payload


def write_runner_metrics(
    project_root: str | Path | None = None,
    *,
    output_path: str | Path | None = None,
    slot_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root = Path(project_root).resolve() if project_root else default_project_root().resolve()
    target = Path(output_path).resolve() if output_path else (root / "runner" / "logs" / "runner_metrics.json")
    payload = collect_runner_metrics(root, slot_summary=slot_summary)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(target))
    return payload
