from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

try:
    from runner.app.session_shards import current_shard_name, default_manifest_path, shard_slot_ids, shard_target_session_id
except Exception:
    def current_shard_name(raw: str = "") -> str:
        return str(raw or "").strip()

    def default_manifest_path() -> Path:
        return Path("")

    def shard_slot_ids(shard_name: str = "", manifest_path: str = "") -> list[str]:
        return []

    def shard_target_session_id(shard_name: str = "", manifest_path: str = "") -> int | None:
        return None

try:
    from runner.models.slot_contract import slot_storage_id
except Exception:
    def slot_storage_id(slot_id: Any) -> str:
        raw = str(slot_id or "").strip()
        if not raw:
            return ""
        lowered = raw.lower()
        digits = ""
        if lowered.startswith(("slot-", "slot_")):
            digits = lowered[5:]
        elif lowered.startswith("slot"):
            digits = lowered[4:]
        elif lowered.isdigit():
            digits = lowered
        digits = "".join(ch for ch in digits if ch.isdigit())
        if digits:
            try:
                return f"slot_{int(digits):02d}"
            except Exception:
                pass
        return raw.replace("-", "_")

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None


def _find_project_root() -> Path:
    try:
        import sys
        for p in sys.path:
            if not p:
                continue
            base = Path(p).resolve()
            if (base / "runner").is_dir():
                return base
    except Exception:
        pass

    this = Path(__file__).resolve()
    for _ in range(6):
        this = this.parent
        if (this / "runner").is_dir():
            return this

    return Path.cwd()


def find_project_root() -> Path:
    return _find_project_root()


def _env_file_candidates(root: Path) -> list[Path]:
    return [
        root / ".env",
        root / "runner" / ".env",
    ]


def find_env_file(root: Path | None = None) -> Path | None:
    base = (root or _find_project_root()).resolve()
    seen: set[str] = set()
    for path in _env_file_candidates(base):
        try:
            key = str(path.resolve())
        except Exception:
            key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.exists() and path.is_file():
            return path
    return None


def read_env_file(path: str | Path | None) -> dict[str, str]:
    if not path:
        return {}
    env_path = Path(path)
    if not env_path.exists() or not env_path.is_file():
        return {}

    result: dict[str, str] = {}
    text = env_path.read_text(encoding="utf-8-sig", errors="ignore")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value:
            result[key] = value
    return result


def load_env(override: bool = False) -> None:
    path = find_env_file()
    if path is None:
        return
    try:
        if load_dotenv is not None:
            load_dotenv(str(path), override=override)
        for key, value in read_env_file(path).items():
            current = os.environ.get(key)
            if override or current is None or not str(current).strip():
                os.environ[key] = value
    except Exception:
        pass


def live_backend_env_missing() -> list[str]:
    missing: list[str] = []
    node_id = (_env("NODE_ID") or _env("RUNNER_ID")).strip()
    backend_url = (_env("RUNNER_CONTROL_PLANE_URL") or _env("BACKEND_URL")).strip()
    redis_url = (_env("BOT_COMMAND_QUEUE_REDIS_URL") or _env("REDIS_URL")).strip()

    if not node_id:
        missing.append("NODE_ID")
    if not backend_url:
        missing.append("BACKEND_URL or RUNNER_CONTROL_PLANE_URL")
    if not _env("BACKEND_API_KEY"):
        missing.append("BACKEND_API_KEY")
    if not redis_url:
        missing.append("REDIS_URL or BOT_COMMAND_QUEUE_REDIS_URL")
    return missing


def ensure_live_backend_env() -> None:
    if not _env_bool("RUNNER_REQUIRE_BACKEND_CONNECTION", True):
        return
    missing = live_backend_env_missing()
    if not missing:
        return
    env_hint = find_env_file() or (find_project_root() / ".env")
    example_hint = find_project_root() / "runner" / "config" / "live_backend.env.example"
    raise SystemExit(
        "[FATAL] Runner live backend is not configured: %s. "
        "Set these values in %s before starting node_control. Example: %s. "
        "For offline local tooling only, set RUNNER_REQUIRE_BACKEND_CONNECTION=0."
        % (", ".join(missing), env_hint, example_hint)
    )


def ensure_required_env() -> None:
    missing: list[str] = []
    if not ((os.getenv("NODE_ID") or "").strip() or (os.getenv("RUNNER_ID") or "").strip()):
        missing.append("NODE_ID")
    elif not (os.getenv("NODE_ID") or "").strip() and (os.getenv("RUNNER_ID") or "").strip():
        os.environ.setdefault("NODE_ID", str(os.getenv("RUNNER_ID") or "").strip())
    templates_root_raw = (os.getenv("RUNNER_TEMPLATES_ROOT") or os.getenv("TEMPLATES_ROOT") or "").strip()
    default_templates_root = (find_project_root() / "engineer" / "templates" / "templates").resolve()
    if not templates_root_raw and default_templates_root.is_dir():
        templates_root_raw = str(default_templates_root)
        os.environ.setdefault("RUNNER_TEMPLATES_ROOT", templates_root_raw)
        os.environ.setdefault("TEMPLATES_ROOT", templates_root_raw)
    if not templates_root_raw:
        missing.append("TEMPLATES_ROOT")
    if missing:
        env_hint = find_env_file() or (find_project_root() / ".env")
        raise SystemExit(
            "[FATAL] Thieu bien moi truong bat buoc: %s. Hay cau hinh file .env tai %s hoac set bien moi truong truoc khi chay."
            % (", ".join(missing), env_hint)
        )
    templates_root = Path(templates_root_raw).expanduser()
    if not templates_root.is_absolute():
        templates_root = (find_project_root() / templates_root).resolve()
    if not templates_root.is_dir() and default_templates_root.is_dir():
        templates_root = default_templates_root
        os.environ["RUNNER_TEMPLATES_ROOT"] = str(templates_root)
        os.environ["TEMPLATES_ROOT"] = str(templates_root)
    if not templates_root.is_dir():
        raise SystemExit("[FATAL] TEMPLATES_ROOT khong ton tai: %s" % templates_root)
    if not (templates_root / "terminal64.exe").is_file():
        raise SystemExit("[FATAL] TEMPLATES_ROOT thieu terminal64.exe: %s" % templates_root)


def _env(name: str, default: str = "") -> str:
    return str(os.getenv(name, default) or default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except Exception:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except Exception:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name, "true" if default else "false").lower()
    return raw in ("1", "true", "yes", "on")


def _env_int_preferred(primary: str, legacy: str, default: int) -> int:
    """Prefer ``primary`` env; if unset, use ``legacy``; if both unset, ``default``."""
    if os.getenv(primary) is not None:
        return _env_int(primary, default)
    if os.getenv(legacy) is not None:
        return _env_int(legacy, default)
    return default


def _env_bool_preferred(primary: str, legacy: str, default: bool) -> bool:
    if os.getenv(primary) is not None:
        return _env_bool(primary, default)
    if os.getenv(legacy) is not None:
        return _env_bool(legacy, default)
    return default


def _env_list(name: str, default: str = "") -> list[str]:
    raw = os.getenv(name)
    text = str(default if raw is None else raw or "").strip()
    if not text or text.lower() in {"0", "false", "no", "none", "off"}:
        return []
    return [item.strip() for item in text.replace(";", ",").split(",") if item.strip()]


def _slot_ids_from_count(count: int, max_slots: int) -> list[str]:
    limit = max(0, min(int(count or 0), int(max_slots or 0)))
    return [f"slot_{idx:02d}" for idx in range(1, limit + 1)]


def _slot_ids_from_csv(raw: str, max_slots: int) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    max_slot_number = max(1, int(max_slots or 1))
    text = str(raw or "").strip()
    if not text or text.lower() in {"0", "false", "no", "none", "off"}:
        return result
    for item in text.replace(";", ",").split(","):
        normalized = slot_storage_id(item)
        if not normalized:
            continue
        digits = "".join(ch for ch in normalized if ch.isdigit())
        if not digits:
            continue
        try:
            number = int(digits)
        except Exception:
            continue
        if number < 1 or number > max_slot_number:
            continue
        slot_id = f"slot_{number:02d}"
        if slot_id in seen:
            continue
        seen.add(slot_id)
        result.append(slot_id)
    return result


def _normalize_backend_runner_api_prefix(raw: str) -> str:
    text = str(raw or "").strip() or "/api/v2"
    if "://" in text:
        text = "/" + text.split("://", 1)[1].split("/", 1)[1] if "/" in text.split("://", 1)[1] else "/api/v2"
    path = "/" + text.strip("/")
    if path == "/":
        path = "/api/v2"
    if path.lower().endswith("/runner"):
        return path
    return f"{path}/runner"


def _resolve_config_path(value: str | Path | None, default: str | Path) -> Path:
    raw = str(value or "").strip()
    path = Path(raw or str(default)).expanduser()
    if not path.is_absolute():
        path = find_project_root() / path
    return path.resolve()


class RunnerEnv:
    def __init__(self) -> None:
        self.node_id = _env("NODE_ID") or _env("RUNNER_ID") or f"node-{os.getpid()}"
        self.require_backend_connection = _env_bool("RUNNER_REQUIRE_BACKEND_CONNECTION", True)
        self.live_backend_config_missing = live_backend_env_missing()
        self.runner_control_plane_url = _env("RUNNER_CONTROL_PLANE_URL").rstrip("/")
        self.backend_url = (self.runner_control_plane_url or _env("BACKEND_URL")).rstrip("/")
        self.backend_api_key = _env("BACKEND_API_KEY")
        self.backend_api_header_name = _env("BACKEND_API_HEADER_NAME", "X-Backend-Api-Key")
        self.backend_auth_bearer_enabled = _env_bool("BACKEND_AUTH_BEARER_ENABLED", True)
        self.publish_backend_stream_mirror = _env_bool("RUNNER_PUBLISH_BACKEND_STREAM_MIRROR", False)
        _transport_raw = _env("RUNNER_COMMAND_TRANSPORT", _env("RUNNER_TRANSPORT", "redis_queue")).lower()
        if _transport_raw and _transport_raw != "redis_queue":
            logging.getLogger(__name__).warning(
                "RUNNER_COMMAND_TRANSPORT/RUNNER_TRANSPORT=%s is ignored; runner only supports redis_queue.",
                _transport_raw,
            )
        self.runner_transport = "redis_queue"
        self.runner_event_retry_sec = max(1.0, _env_float("RUNNER_EVENT_RETRY_SEC", 5.0))
        self.runner_registration_enabled = _env_bool("RUNNER_REGISTRATION_ENABLED", True)
        self.runner_registration_interval_sec = max(10.0, _env_float("RUNNER_REGISTRATION_INTERVAL_SEC", 30.0))
        self.runner_label = _env("RUNNER_LABEL", self.node_id)
        self.runner_host = _env("RUNNER_HOST", os.getenv("COMPUTERNAME", ""))
        self.telegram_error_alerts_enabled = _env_bool("RUNNER_TELEGRAM_ERROR_ALERTS_ENABLED", True)
        self.telegram_error_bot_token = _env("RUNNER_TELEGRAM_BOT_TOKEN", _env("TELEGRAM_BOT_TOKEN"))
        self.telegram_error_chat_id = _env(
            "RUNNER_TELEGRAM_ERROR_CHAT_ID",
            _env("TELEGRAM_GROUP_REPORT_ID", _env("TELEGRAM_CHAT_ID", "-1003742123017")),
        )
        self.telegram_error_tls_verify = _env_bool("RUNNER_TELEGRAM_ERROR_TLS_VERIFY", True)
        self.telegram_error_timeout_sec = max(0.2, _env_float("RUNNER_TELEGRAM_ERROR_TIMEOUT_SEC", 1.5))
        self.telegram_error_dedupe_sec = max(0.0, _env_float("RUNNER_TELEGRAM_ERROR_DEDUPE_SEC", 60.0))
        self.telegram_error_max_text_chars = max(500, _env_int("RUNNER_TELEGRAM_ERROR_MAX_TEXT_CHARS", 3500))
        # Writer/master URL only (BOT_COMMAND_QUEUE_REDIS_URL overrides REDIS_URL). Do not point at a read replica.
        _bcq = _env("BOT_COMMAND_QUEUE_REDIS_URL")
        _ru = _env("REDIS_URL")
        _default_redis = "redis://127.0.0.1:6379/0"
        self.redis_url = _bcq or _ru or _default_redis

        self.redis_role_enforce_master = _env_bool("REDIS_ROLE_ENFORCE_MASTER", True)
        self.redis_role_retry_initial_sec = max(0.5, _env_float("REDIS_ROLE_RETRY_INITIAL_SEC", 2.0))
        self.redis_role_retry_max_sec = max(
            self.redis_role_retry_initial_sec, _env_float("REDIS_ROLE_RETRY_MAX_SEC", 60.0)
        )
        # 0 = never abort; N>0 = stop gateway after N recovery cycles (runtime) or N startup role attempts
        self.redis_reconnect_abort_after = max(0, _env_int("REDIS_RECONNECT_ABORT_AFTER", 0))

        self.command_stream_key = _env("MT5_COMMAND_STREAM_KEY", "stream:mt5:commands")
        self.node_command_stream = f"{self.command_stream_key.rstrip(':')}:{self.node_id}"
        self.event_stream_key = _env("MT5_EVENT_STREAM_KEY", "stream:mt5:events")
        self.runner_command_queue_key = _env("MT5_RUNNER_COMMAND_QUEUE", f"mt5:runner:{self.node_id}:commands")
        self.runner_verification_queue_key = _env("MT5_RUNNER_VERIFICATION_QUEUE", f"mt5:runner:{self.node_id}:verification")
        self.execution_command_stream_key = _env("MT5_EXECUTION_COMMAND_STREAM", "mt5:execution:commands")
        self.execution_event_stream_key = _env("MT5_EXECUTION_EVENT_STREAM", "mt5:execution:events")
        self.backend_api_prefix = _env("BACKEND_RUNNER_API_PREFIX", "/api/v2").strip() or "/api/v2"
        self.backend_runner_api_prefix = _normalize_backend_runner_api_prefix(self.backend_api_prefix)

        self.consumer_group_global = _env("MT5_RUNNER_GLOBAL_CONSUMER_GROUP", "cg:mt5:runner")
        self.consumer_group_node = _env("MT5_RUNNER_NODE_CONSUMER_GROUP", f"cg:mt5:runner:{self.node_id}")
        self.consumer_name = _env("MT5_RUNNER_CONSUMER_NAME", self.node_id)

        self.heartbeat_sec = max(3, _env_int("HEARTBEAT_SEC", 10))
        self.worker_telemetry_sec = max(5, _env_int("WORKER_TELEMETRY_SEC", 15))
        self.command_block_ms = max(1000, _env_int("COMMAND_BLOCK_MS", 5000))
        self.command_read_count = max(1, _env_int("COMMAND_READ_COUNT", 20))
        self.command_execution_timeout_sec = max(10.0, _env_float("RUNNER_COMMAND_EXECUTION_TIMEOUT_SEC", 180.0))
        self.verification_dispatch_poll_sec = max(0.1, _env_float("RUNNER_VERIFICATION_DISPATCH_POLL_SEC", 0.2))
        self.verification_callback_retry_sec = max(1.0, _env_float("RUNNER_VERIFICATION_CALLBACK_RETRY_SEC", 5.0))
        self.verification_callback_max_attempts = max(1, _env_int("RUNNER_VERIFICATION_CALLBACK_MAX_ATTEMPTS", 30))
        self.verification_use_template = _env_bool("RUNNER_VERIFICATION_USE_TEMPLATE", False)
        self.verification_template_slot_id = _env("RUNNER_VERIFICATION_TEMPLATE_SLOT_ID", "template") or "template"
        self.verification_subprocess_enabled = _env_bool("RUNNER_VERIFICATION_SUBPROCESS_ENABLED", True)
        self.verification_warm_attach_enabled = _env_bool("RUNNER_VERIFICATION_WARM_ATTACH_ENABLED", True)
        self.verification_warm_attach_timeout_sec = max(1.0, _env_float("RUNNER_VERIFICATION_WARM_ATTACH_TIMEOUT_SEC", 3.0))
        self.template_verification_worker_enabled = _env_bool(
            "RUNNER_TEMPLATE_VERIFICATION_WORKER_ENABLED",
            self.verification_use_template,
        )
        self.template_verification_no_kill = _env_bool("RUNNER_TEMPLATE_VERIFICATION_NO_KILL", True)
        self.template_terminal_lock_timeout_sec = max(0.2, _env_float("RUNNER_TEMPLATE_TERMINAL_LOCK_TIMEOUT_SEC", 7.0))
        self.template_terminal_lock_stale_sec = max(15.0, _env_float("RUNNER_TEMPLATE_TERMINAL_LOCK_STALE_SEC", 120.0))
        self.slot_worker_owns_mt5 = _env_bool("RUNNER_SLOT_WORKER_OWNS_MT5", True)
        self.slot_adapter_sidecar_enabled = _env_bool("RUNNER_SLOT_ADAPTER_SIDECAR_ENABLED", not self.slot_worker_owns_mt5)
        self.slot_terminal_lock_timeout_sec = max(0.2, _env_float("RUNNER_SLOT_TERMINAL_LOCK_TIMEOUT_SEC", 15.0))
        self.slot_terminal_lock_stale_sec = max(15.0, _env_float("RUNNER_SLOT_TERMINAL_LOCK_STALE_SEC", 300.0))
        self.require_ipc_ready_for_start = _env_bool("RUNNER_REQUIRE_IPC_READY_FOR_START", True)
        self.strict_db_credential_source = _env_bool("RUNNER_STRICT_DB_CREDENTIAL_SOURCE", True)
        self.allow_legacy_slot_credential_fallback = _env_bool(
            "ALLOW_LEGACY_SLOT_CREDENTIAL_FALLBACK",
            _env_bool("RUNNER_ALLOW_LEGACY_SLOT_CREDENTIAL_FALLBACK", False),
        )
        self.runtime_secret_ttl_sec = max(30.0, _env_float("RUNNER_RUNTIME_SECRET_TTL_SEC", 600.0))
        self.ipc_ready_freshness_sec = max(0.0, _env_float("RUNNER_IPC_READY_FRESHNESS_SEC", 3600.0))
        self.require_resident_worker_for_start = _env_bool("RUNNER_REQUIRE_RESIDENT_WORKER_FOR_START", True)
        self.resident_worker_freshness_sec = max(0.0, _env_float("RUNNER_RESIDENT_WORKER_FRESHNESS_SEC", 120.0))
        # Verification through an interactive MT5 template terminal is log-driven.
        # A 5-6s timeout is too short for first-run/warm terminal lanes and causes
        # silent terminals to be misreported before MT5 can emit account auth logs.
        verification_terminal_log_timeout_floor_sec = 20.0
        self.verification_terminal_log_timeout_sec = max(
            verification_terminal_log_timeout_floor_sec,
            _env_float("RUNNER_VERIFICATION_TERMINAL_LOG_TIMEOUT_SEC", verification_terminal_log_timeout_floor_sec),
        )
        verification_subprocess_timeout_floor_sec = max(
            26.0,
            self.verification_warm_attach_timeout_sec + 2.0,
            self.verification_terminal_log_timeout_sec + 6.0,
        )
        verification_subprocess_timeout_default_sec = max(20.0, verification_subprocess_timeout_floor_sec)
        verification_subprocess_timeout_default_cap_sec = max(26.0, verification_subprocess_timeout_default_sec)
        self.verification_subprocess_timeout_cap_sec = max(
            verification_subprocess_timeout_floor_sec,
            _env_float("RUNNER_VERIFICATION_SUBPROCESS_TIMEOUT_CAP_SEC", verification_subprocess_timeout_default_cap_sec),
        )
        self.verification_subprocess_timeout_sec = min(
            self.verification_subprocess_timeout_cap_sec,
            max(
                verification_subprocess_timeout_floor_sec,
                _env_float("RUNNER_VERIFICATION_SUBPROCESS_TIMEOUT_SEC", verification_subprocess_timeout_default_sec),
            ),
        )
        self.verification_hard_cap_sec = max(
            verification_subprocess_timeout_floor_sec,
            _env_float("RUNNER_VERIFICATION_HARD_CAP_SEC", self.verification_subprocess_timeout_sec),
        )
        self.verification_execution_timeout_sec = max(10.0, _env_float("RUNNER_VERIFICATION_TIMEOUT_SEC", 180.0))
        self.verification_bundle_fetch_timeout_sec = max(
            0.5,
            _env_float(
                "RUNNER_VERIFICATION_BUNDLE_FETCH_TIMEOUT_SEC",
                min(3.0, max(0.5, self.verification_hard_cap_sec / 3.0)),
            ),
        )
        self.backend_http_timeout_sec = max(0.5, _env_float("BACKEND_HTTP_TIMEOUT_SEC", 10.0))
        self.verification_recovery_request_timeout_sec = max(
            5.0,
            _env_float("RUNNER_VERIFICATION_RECOVERY_REQUEST_TIMEOUT_SEC", 90.0),
        )
        self.interactive_mt5_handoff_enabled = _env_bool("INTERACTIVE_MT5_HANDOFF_ENABLED", True)
        self.interactive_verification_handoff_enabled = _env_bool(
            "RUNNER_INTERACTIVE_VERIFICATION_HANDOFF_ENABLED",
            self.interactive_mt5_handoff_enabled,
        )
        self.verification_slot_cooldown_sec = max(
            15.0,
            _env_float(
                "RUNNER_VERIFICATION_SLOT_COOLDOWN_SEC",
                _env_float("SLOT_RESPAWN_COOLDOWN_SEC", _env_float("WARM_POOL_COOLDOWN_SEC", 120.0)),
            ),
        )
        # Stale pending entries (crash before ACK) are recovered via XAUTOCLAIM in the gateway.
        # Prefer MT5_XAUTOCLAIM_*; MT5_RECLAIM_* remains supported as legacy alias.
        self.redis_xautoclaim_min_idle_ms = max(
            1000,
            _env_int_preferred("MT5_XAUTOCLAIM_MIN_IDLE_MS", "MT5_RECLAIM_MIN_IDLE_MS", 60000),
        )
        self.redis_xautoclaim_poll_sec = max(
            1,
            _env_int_preferred("MT5_XAUTOCLAIM_POLL_SEC", "MT5_RECLAIM_POLL_SEC", 5),
        )
        self.redis_xautoclaim_batch = max(
            1,
            _env_int_preferred("MT5_XAUTOCLAIM_BATCH", "MT5_RECLAIM_BATCH", 25),
        )
        self.redis_xautoclaim_enabled = _env_bool_preferred(
            "MT5_XAUTOCLAIM_ENABLED",
            "MT5_RECLAIM_ENABLED",
            True,
        )
        # Back-compat: old RunnerEnv attribute names (same values as redis_xautoclaim_*).
        self.redis_reclaim_min_idle_ms = self.redis_xautoclaim_min_idle_ms
        self.redis_reclaim_poll_sec = self.redis_xautoclaim_poll_sec
        self.redis_reclaim_batch = self.redis_xautoclaim_batch
        self.redis_reclaim_enabled = self.redis_xautoclaim_enabled

        self.runner_id = _env("RUNNER_ID", _env("NODE_ID", self.node_id))
        self.runner_broker = _env("RUNNER_BROKER")
        # SaaS architectural constraint: 1 Windows runner node = max 10 MT5 slots.
        # Scale horizontally (more nodes), never vertically (more slots/node) —
        # enforced as a hard ceiling here so misconfigured env vars cannot push
        # this VPS into broker rate-limit / IO-saturation territory.
        # See docs/LOGGING_CONVENTION.md context + ``engineer/slot.json``.
        _NODE_SLOT_CEILING = 10
        _requested_max_slots = _env_int("RUNNER_MAX_SLOTS", _env_int("MT5_MAX_INSTANCES", _env_int("MAX_SLOTS", _NODE_SLOT_CEILING)))
        self.max_slots = max(1, min(_NODE_SLOT_CEILING, _requested_max_slots))
        if _requested_max_slots > _NODE_SLOT_CEILING:
            import logging as _logging
            _logging.getLogger("runner.app.shared.config").warning(
                "RUNNER_MAX_SLOTS request exceeds per-node SaaS ceiling; clamping",
                extra={
                    "phase": "env_load",
                    "reason": "max_slots_clamped",
                    "requested": _requested_max_slots,
                    "ceiling": _NODE_SLOT_CEILING,
                    "applied": self.max_slots,
                    "hint": "scale horizontally with more runner nodes; do not raise per-node slot count",
                },
            )
        self.scale_vps_redirect_at = max(1, min(self.max_slots, _env_int("RUNNER_SCALE_REDIRECT_AT", min(self.max_slots, 13))))
        self.scale_vps_hard_limit = max(
            self.scale_vps_redirect_at,
            min(self.max_slots, _env_int("RUNNER_SCALE_HARD_LIMIT", self.max_slots)),
        )
        self.scale_vps_enforce_redirect = _env_bool("RUNNER_SCALE_ENFORCE_REDIRECT", True)
        explicit_always_on_slots = _slot_ids_from_csv(_env("RUNNER_ALWAYS_ON_SLOT_IDS"), self.max_slots)
        self.always_on_slot_count = max(
            0,
            min(self.max_slots, _env_int("RUNNER_ALWAYS_ON_SLOT_COUNT", 0)),
        )
        self.always_on_slots_enabled = _env_bool(
            "RUNNER_ALWAYS_ON_SLOTS_ENABLED",
            bool(explicit_always_on_slots or self.always_on_slot_count),
        )
        self.always_on_slot_ids = tuple(
            explicit_always_on_slots
            if self.always_on_slots_enabled and explicit_always_on_slots
            else (
                _slot_ids_from_count(self.always_on_slot_count, self.max_slots)
                if self.always_on_slots_enabled
                else []
            )
        )
        self._always_on_slot_id_set = frozenset(self.always_on_slot_ids)
        self.warm_pool_size = max(0, _env_int("WARM_POOL_SIZE", 0))
        self.warm_pool_refill_sec = max(1, _env_int("WARM_POOL_REFILL_SEC", 5))
        self.warm_pool_initial_delay_sec = max(0, _env_int("WARM_POOL_INITIAL_DELAY_SEC", 2))
        self.slot_respawn_cooldown_sec = max(30, _env_int("SLOT_RESPAWN_COOLDOWN_SEC", _env_int("WARM_POOL_COOLDOWN_SEC", 120)))

        self.mt5_spawn_interval_sec = max(0, _env_float("MT5_SPAWN_INTERVAL_SEC", 5.0))
        self.cold_start_concurrency = max(1, _env_int("COLD_START_CONCURRENCY", 1))
        self.control_plane_consumer_count = max(1, _env_int("RUNNER_QUEUE_CONSUMERS", max(2, self.cold_start_concurrency)))
        _force_default = _env_int("WARM_POOL_SIZE", 0) == 0
        self.force_cold_start = _env_bool("FORCE_COLD_START", _force_default)
        self.stop_bot_use_soft_detach = _env_bool("STOP_BOT_USE_SOFT_DETACH", True)
        self.stop_bot_soft_detach_timeout_sec = max(
            0.5,
            _env_float("STOP_BOT_SOFT_DETACH_TIMEOUT_SEC", 2.0),
        )
        self.stop_bot_hard_kill_on_soft_timeout = _env_bool("STOP_BOT_HARD_KILL_ON_SOFT_TIMEOUT", True)
        # Product STOP_BOT stops only the bot Python worker and keeps the verified MT5 terminal/account open.
        # Set STOP_BOT_KEEP_PREPARED_SESSION=1 only for the old prepared-worker reuse mode.
        self.stop_bot_keep_prepared_session = _env_bool("STOP_BOT_KEEP_PREPARED_SESSION", False)
        self.stop_bot_strategy_join_timeout_sec = max(
            0.2,
            _env_float("STOP_BOT_STRATEGY_JOIN_TIMEOUT_SEC", 1.0),
        )
        self.force_logout_on_stop = _env_bool("FORCE_LOGOUT_ON_STOP", True)
        self.warm_reinit_after_job = _env_bool("WARM_REINIT_AFTER_JOB", False)
        self.sticky_slot_midnight_release_enabled = _env_bool("STICKY_SLOT_MIDNIGHT_RELEASE_ENABLED", True)
        self.sticky_slot_midnight_release_timezone = _env(
            "STICKY_SLOT_MIDNIGHT_RELEASE_TIMEZONE",
            "Asia/Ho_Chi_Minh",
        )
        default_slots_dir = str((find_project_root() / "engineer" / "slots").resolve())
        slots_root = _env("RUNNER_SLOTS_ROOT", _env("MT5_INSTANCES_DIR", default_slots_dir))
        self.runner_slots_root = str(_resolve_config_path(slots_root, default_slots_dir))
        self.mt5_instances_dir = self.runner_slots_root
        default_templates_root = (find_project_root() / "engineer" / "templates" / "templates").resolve()
        templates_root = _env("RUNNER_TEMPLATES_ROOT", _env("TEMPLATES_ROOT", str(default_templates_root)))
        try:
            templates_root_path = _resolve_config_path(templates_root, str(default_templates_root))
            if not templates_root_path.is_dir() and default_templates_root.is_dir():
                templates_root_path = default_templates_root
            self.templates_root = str(templates_root_path)
        except Exception:
            self.templates_root = templates_root
        self.runner_templates_root = self.templates_root
        self.runner_packages_root = str(
            _resolve_config_path(
                _env("RUNNER_PACKAGES_ROOT", str((find_project_root() / "engineer" / "packages").resolve())),
                str((find_project_root() / "engineer" / "packages").resolve()),
            )
        )
        self.runner_verify_root = str(
            _resolve_config_path(
                _env("RUNNER_VERIFY_ROOT", str((find_project_root() / "engineer" / "verify").resolve())),
                str((find_project_root() / "engineer" / "verify").resolve()),
            )
        )
        self.runner_ops_root = str(
            _resolve_config_path(
                _env("RUNNER_OPS_ROOT", str((find_project_root() / "ops").resolve())),
                str((find_project_root() / "ops").resolve()),
            )
        )
        self.runner_verify_workers_per_broker = max(0, _env_int("RUNNER_VERIFY_WORKERS_PER_BROKER", 0))
        self.runner_interactive_session_required = _env_bool("RUNNER_INTERACTIVE_SESSION_REQUIRED", True)
        self.template_terminal_path = _env(
            "RUNNER_TEMPLATE_TERMINAL_PATH",
            str((Path(self.templates_root).resolve() / "terminal64.exe").resolve()),
        )
        self.session_shard_id = current_shard_name(_env("SESSION_SHARD_ID") or _env("CNTX_MT5_SHARD_NAME"))
        self.session_shard_manifest_path = str(default_manifest_path()) if self.session_shard_id else _env("SESSION_SHARD_MANIFEST_PATH")
        self.session_shard_target_session_id = shard_target_session_id(
            self.session_shard_id,
            self.session_shard_manifest_path,
        )
        self.session_shard_slot_ids = shard_slot_ids(
            self.session_shard_id,
            self.session_shard_manifest_path,
        )

        self.mt5_boot_timeout_sec = max(5.0, _env_float("MT5_BOOT_TIMEOUT_SEC", 45.0))
        self.start_bot_interactive_handoff_timeout_sec = min(
            2.0,
            max(
                0.5,
                _env_float("START_BOT_INTERACTIVE_HANDOFF_TIMEOUT_SEC", 2.0),
            ),
        )
        self.start_bot_interactive_handoff_final_timeout_sec = min(
            45.0,
            max(
                self.start_bot_interactive_handoff_timeout_sec,
                _env_float(
                    "START_BOT_INTERACTIVE_HANDOFF_FINAL_TIMEOUT_SEC",
                    max(30.0, self.warm_pool_refill_sec + 20.0),
                ),
            ),
        )
        self.start_bot_attached_ready_timeout_sec = max(
            0.5,
            _env_float("START_BOT_ATTACHED_READY_TIMEOUT_SEC", 30.0),
        )
        self.start_bot_prepared_ready_timeout_sec = max(
            0.5,
            _env_float("START_BOT_PREPARED_READY_TIMEOUT_SEC", 2.0),
        )
        self.mt5_init_boot_wait_sec = max(0.5, _env_float("MT5_INIT_BOOT_WAIT_SEC", 6.0))
        self.mt5_init_poll_sec = max(0.1, _env_float("MT5_INIT_POLL_SEC", 0.5))
        self.mt5_init_retry_count = max(0, _env_int("MT5_INIT_RETRY_COUNT", 2))
        self.mt5_login_timeout_sec = max(5.0, _env_float("MT5_LOGIN_TIMEOUT_SEC", 120.0))
        self.verification_mt5_init_timeout_sec = max(
            self.mt5_boot_timeout_sec,
            _env_float("RUNNER_VERIFICATION_MT5_INIT_TIMEOUT_SEC", max(120.0, self.mt5_boot_timeout_sec)),
        )
        self.verification_mt5_init_retry_count = max(0, _env_int("RUNNER_VERIFICATION_MT5_INIT_RETRY_COUNT", 1))
        self.mt5_connect_timeout_sec = max(5.0, _env_float("MT5_CONNECT_TIMEOUT_SEC", 30.0))
        self.mt5_auto_recovery_enabled = _env_bool("RUNNER_MT5_AUTO_RECOVERY_ENABLED", True)
        self.mt5_recover_fatal_runtime_state = _env_bool("RUNNER_MT5_RECOVER_FATAL_RUNTIME_STATE", False)
        self.mt5_auto_recovery_poll_sec = max(1.0, _env_float("RUNNER_MT5_AUTO_RECOVERY_POLL_SEC", 5.0))
        self.mt5_recovery_cooldown_sec = max(5.0, _env_float("RUNNER_MT5_RECOVERY_COOLDOWN_SEC", 15.0))
        self.mt5_recovery_max_attempts = max(1, _env_int("RUNNER_MT5_RECOVERY_MAX_ATTEMPTS", 3))
        self.mt5_recovery_boot_timeout_sec = max(
            self.mt5_boot_timeout_sec,
            _env_float("RUNNER_MT5_RECOVERY_BOOT_TIMEOUT_SEC", max(240.0, self.mt5_boot_timeout_sec * 4.0)),
        )
        self.bot_snapshot_sec = max(0.0, _env_float("RUNNER_BOT_SNAPSHOT_SEC", 30.0))
        self.prepared_session_ttl_sec = max(0.0, _env_float("PREPARED_SESSION_TTL_SEC", _env_float("MT5_PREPARED_HOLD_SEC", 300.0)))
        self.mt5_warm_server = _env("MT5_WARM_SERVER")
        self.login_concurrency_per_server = max(1, _env_int("LOGIN_CONCURRENCY_PER_SERVER", 1))

        self.idle_template_mode = True
        self.disable_warm_standby = _env_bool("DISABLE_WARM_STANDBY", False)
        # Clean-slot production mode kills only the terminal64.exe whose exe path
        # exactly matches the target slot terminal path. It never taskkills MT5 by name.
        self.kill_terminal_on_stop = _env_bool("RUNNER_KILL_SLOT_TERMINAL_ON_STOP", False)
        self.kill_terminal_before_start = _env_bool("RUNNER_KILL_SLOT_TERMINAL_BEFORE_START", False)
        self.clean_slot_runtime_enabled = bool(self.kill_terminal_on_stop or self.kill_terminal_before_start)
        if self.clean_slot_runtime_enabled:
            self.warm_pool_size = 0
            self.always_on_slot_count = 0
            self.always_on_slots_enabled = False
            self.always_on_slot_ids = ()
            self._always_on_slot_id_set = frozenset()
            self.disable_warm_standby = True
        self.kill_terminal_on_detach = _env_bool("KILL_TERMINAL_ON_DETACH", False)
        self.kill_terminal_on_profile_purge = False
        self.no_parking_mode = _env_bool("NO_PARKING_MODE", False)
        self.parking_enabled = _env_bool("PARKING_ENABLED", True)
        self.parking_on_soft_detach = _env_bool("PARKING_ON_SOFT_DETACH", True)
        self.parking_disable_algo = _env_bool("PARKING_DISABLE_ALGO", True)
        self.parking_allow_trading = _env_bool("PARKING_ALLOW_TRADING", False)
        self.parking_login = _env_int("PARKING_LOGIN", 0)
        self.parking_password = _env("PARKING_PASSWORD")
        self.parking_server = _env("PARKING_SERVER")

        # SaaS: prepare_account does not open MT5 by default; set PREPARE_ACCOUNT_LEGACY_MT5=1 to restore old spawn.
        self.prepare_account_legacy_mt5 = _env_bool("PREPARE_ACCOUNT_LEGACY_MT5", False)

        self.cntx_root = Path(_env("CNTX_ROOT", str(find_project_root()))).resolve()
        worker_python_raw = _env("RUNNER_MT5_WORKER_PYTHON") or _env("RUNNER_WORKER_PYTHON")
        default_worker_python = (self.cntx_root / ".runtime" / "Python312" / "python.exe").resolve()
        worker_python = Path(worker_python_raw).expanduser().resolve() if worker_python_raw else default_worker_python
        self.worker_python = str(worker_python if worker_python.exists() else Path(sys.executable).resolve())
        default_bot_trading_root = (find_project_root() / "bot-trading").resolve()
        self.bot_trading_root = str(Path(_env("BOT_TRADING_ROOT", str(default_bot_trading_root))).expanduser().resolve())
        self.runner_bot_catalog_enabled = _env_bool("RUNNER_BOT_CATALOG_ENABLED", True)
        # XAU-60 is retired from the product catalog by default. Keep this as a config list so
        # future removals do not require editing the bot package or Linux backend from Windows.
        self.runner_bot_catalog_excluded_bots = _env_list("RUNNER_BOT_CATALOG_EXCLUDED_BOTS", "XAU-60")

        app_dir = Path(__file__).resolve().parents[1]
        project_root = Path(__file__).resolve().parents[2]

        env_storage = _env("RUNNER_STORAGE_DIR")
        self.storage_dir = Path(env_storage).resolve() if env_storage else (app_dir / "storage").resolve()
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        env_runtime_secrets = _env("RUNNER_RUNTIME_SECRETS_DIR")
        self.runtime_secrets_dir = (
            Path(env_runtime_secrets).resolve() if env_runtime_secrets else (self.storage_dir / "runtime_secrets").resolve()
        )

        (self.storage_dir / "pending_jobs").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "active_jobs").mkdir(parents=True, exist_ok=True)
        self.runtime_secrets_dir.mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "warm_inbox").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "prepared_inbox").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "detach_signals").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "detach_ack").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "slot_unhealthy").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "warm_registry").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "execution_requests").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "execution_responses").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "execution_snapshots").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "interactive_launch_requests").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "interactive_launch_responses").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "interactive_verification_requests").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "interactive_verification_responses").mkdir(parents=True, exist_ok=True)

        env_logs = _env("RUNNER_LOGS_DIR")
        self._logs_dir = Path(env_logs).resolve() if env_logs else (project_root / "logs").resolve()
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        (self._logs_dir / "slots").mkdir(parents=True, exist_ok=True)

        if self.backend_url and not self.backend_api_key:
            logging.getLogger(__name__).warning(
                "BACKEND_URL is set but BACKEND_API_KEY is empty: POST /api/nodes/report may be "
                "rejected (401). Linux Store.get_best_node() will not select this node "
                "(user-visible: no_runner_available)."
            )

    @property
    def logs_dir(self) -> Path:
        return self._logs_dir

    def slot_is_always_on(self, slot_id: Any) -> bool:
        if not bool(getattr(self, "always_on_slots_enabled", False)):
            return False
        return slot_storage_id(slot_id) in getattr(self, "_always_on_slot_id_set", frozenset())

    def pending_jobs_dir(self) -> Path:
        return (self.storage_dir / "pending_jobs").resolve()

    def active_jobs_dir(self) -> Path:
        return (self.storage_dir / "active_jobs").resolve()

    def slots_logs_dir(self) -> Path:
        return (self._logs_dir / "slots").resolve()

    def warm_inbox_dir(self) -> Path:
        p = (self.storage_dir / "warm_inbox").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def prepared_inbox_dir(self) -> Path:
        p = (self.storage_dir / "prepared_inbox").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def detach_signals_dir(self) -> Path:
        p = (self.storage_dir / "detach_signals").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def detach_ack_dir(self) -> Path:
        p = (self.storage_dir / "detach_ack").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def slot_unhealthy_dir(self) -> Path:
        p = (self.storage_dir / "slot_unhealthy").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def warm_registry_dir(self) -> Path:
        p = (self.storage_dir / "warm_registry").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def execution_requests_dir(self, slot_id: str | None = None) -> Path:
        p = (self.storage_dir / "execution_requests").resolve()
        if slot_id:
            p = p / slot_storage_id(slot_id)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def execution_responses_dir(self, slot_id: str | None = None) -> Path:
        p = (self.storage_dir / "execution_responses").resolve()
        if slot_id:
            p = p / slot_storage_id(slot_id)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def execution_snapshots_dir(self) -> Path:
        p = (self.storage_dir / "execution_snapshots").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def execution_idempotency_dir(self) -> Path:
        p = (self.storage_dir / "execution_idempotency").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def interactive_launch_requests_dir(self) -> Path:
        p = (self.storage_dir / "interactive_launch_requests").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def interactive_launch_responses_dir(self) -> Path:
        p = (self.storage_dir / "interactive_launch_responses").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def interactive_verification_requests_dir(self) -> Path:
        p = (self.storage_dir / "interactive_verification_requests").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def interactive_verification_responses_dir(self) -> Path:
        p = (self.storage_dir / "interactive_verification_responses").resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

