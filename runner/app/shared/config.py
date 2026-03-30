from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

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
            if (base / "spider" / "runner").is_dir():
                return base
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


def load_env(override: bool = False) -> None:
    root = _find_project_root()
    candidates: list[Path] = []

    if os.name == "nt":
        candidates.append(Path(r"C:\he_thong_spider\spider\spider\.env"))

    candidates.extend([
        root / ".env",
        root / "spider" / "spider" / ".env",
        root / "runner" / ".env",
        root / "spider" / ".env",
    ])

    if os.name == "nt":
        candidates.append(Path(r"C:\he_thong_spider\.env"))

    for path in candidates:
        if not path.exists() or not path.is_file():
            continue
        try:
            if load_dotenv is not None:
                load_dotenv(str(path), override=override)
            else:
                text = path.read_text(encoding="utf-8", errors="ignore")
                for line in text.splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    key = key.strip()
                    value = value.strip().strip('"').strip("'")
                    if override:
                        os.environ[key] = value
                    elif key not in os.environ:
                        os.environ[key] = value
            break
        except Exception:
            continue


def ensure_required_env() -> None:
    missing: list[str] = []
    if not (os.getenv("NODE_ID") or "").strip():
        missing.append("NODE_ID")
    if not (os.getenv("TEMPLATES_ROOT") or "").strip():
        missing.append("TEMPLATES_ROOT")
    if missing:
        raise SystemExit(
            "[FATAL] Thieu bien moi truong bat buoc: %s. Hay cau hinh file .env tai C:\\he_thong_spider\\spider\\spider\\.env"
            % ", ".join(missing)
        )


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


class RunnerEnv:
    def __init__(self) -> None:
        self.node_id = _env("NODE_ID") or f"node-{os.getpid()}"
        self.backend_url = _env("BACKEND_URL").rstrip("/")
        self.backend_api_key = _env("BACKEND_API_KEY")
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

        self.consumer_group_global = _env("MT5_RUNNER_GLOBAL_CONSUMER_GROUP", "cg:mt5:runner")
        self.consumer_group_node = _env("MT5_RUNNER_NODE_CONSUMER_GROUP", f"cg:mt5:runner:{self.node_id}")
        self.consumer_name = _env("MT5_RUNNER_CONSUMER_NAME", self.node_id)

        self.heartbeat_sec = max(3, _env_int("HEARTBEAT_SEC", 10))
        self.worker_telemetry_sec = max(5, _env_int("WORKER_TELEMETRY_SEC", 15))
        self.command_block_ms = max(1000, _env_int("COMMAND_BLOCK_MS", 5000))
        self.command_read_count = max(1, _env_int("COMMAND_READ_COUNT", 20))
        # Stale pending entries (crash before ACK) are reclaimed via XAUTOCLAIM in the gateway.
        self.redis_reclaim_min_idle_ms = max(1000, _env_int("MT5_RECLAIM_MIN_IDLE_MS", 60000))
        self.redis_reclaim_poll_sec = max(1, _env_int("MT5_RECLAIM_POLL_SEC", 5))
        self.redis_reclaim_batch = max(1, _env_int("MT5_RECLAIM_BATCH", 25))
        self.redis_reclaim_enabled = _env_bool("MT5_RECLAIM_ENABLED", True)

        self.max_slots = max(1, _env_int("MT5_MAX_INSTANCES", _env_int("MAX_SLOTS", 70)))
        self.warm_pool_size = max(0, _env_int("WARM_POOL_SIZE", 3))
        self.warm_pool_refill_sec = max(1, _env_int("WARM_POOL_REFILL_SEC", 5))
        self.warm_pool_initial_delay_sec = max(0, _env_int("WARM_POOL_INITIAL_DELAY_SEC", 2))
        self.slot_respawn_cooldown_sec = max(30, _env_int("SLOT_RESPAWN_COOLDOWN_SEC", _env_int("WARM_POOL_COOLDOWN_SEC", 120)))

        self.mt5_spawn_interval_sec = max(0, _env_float("MT5_SPAWN_INTERVAL_SEC", 5.0))
        self.cold_start_concurrency = max(1, _env_int("COLD_START_CONCURRENCY", 2))
        _force_default = _env_int("WARM_POOL_SIZE", 0) == 0
        self.force_cold_start = _env_bool("FORCE_COLD_START", _force_default)
        self.stop_bot_use_soft_detach = _env_bool("STOP_BOT_USE_SOFT_DETACH", True)
        self.force_logout_on_stop = _env_bool("FORCE_LOGOUT_ON_STOP", True)
        self.warm_reinit_after_job = _env_bool("WARM_REINIT_AFTER_JOB", False)
        self.mt5_instances_dir = _env("MT5_INSTANCES_DIR")
        self.templates_root = _env("TEMPLATES_ROOT")

        self.mt5_boot_timeout_sec = max(5.0, _env_float("MT5_BOOT_TIMEOUT_SEC", 45.0))
        self.mt5_init_boot_wait_sec = max(0.5, _env_float("MT5_INIT_BOOT_WAIT_SEC", 6.0))
        self.mt5_init_poll_sec = max(0.1, _env_float("MT5_INIT_POLL_SEC", 0.5))
        self.mt5_init_retry_count = max(0, _env_int("MT5_INIT_RETRY_COUNT", 2))
        self.mt5_connect_timeout_sec = max(5.0, _env_float("MT5_CONNECT_TIMEOUT_SEC", 30.0))
        self.prepared_session_ttl_sec = max(0.0, _env_float("PREPARED_SESSION_TTL_SEC", _env_float("MT5_PREPARED_HOLD_SEC", 300.0)))
        self.mt5_warm_server = _env("MT5_WARM_SERVER")
        self.login_concurrency_per_server = max(1, _env_int("LOGIN_CONCURRENCY_PER_SERVER", 1))

        self.parking_enabled = _env_bool("PARKING_ACCOUNT_ENABLED", True)
        self.parking_on_soft_detach = _env_bool("PARKING_ON_SOFT_DETACH", True)
        self.parking_login = _env_int("PARKING_LOGIN", 0)
        self.parking_password = _env("PARKING_PASSWORD")
        self.parking_server = _env("PARKING_SERVER", "Exness-MT5Trial6")
        self.parking_disable_algo = _env_bool("PARKING_DISABLE_ALGO", True)
        self.parking_verify_timeout_sec = max(5.0, _env_float("PARKING_VERIFY_TIMEOUT_SEC", 20.0))

        # No-parking / cold-idle migration (rollback: unset env vars)
        self.no_parking_mode = _env_bool("NO_PARKING_MODE", False)
        self.disable_warm_standby = _env_bool("DISABLE_WARM_STANDBY", False)
        self.kill_terminal_on_stop = _env_bool("KILL_TERMINAL_ON_STOP", False)
        self.kill_terminal_on_detach = _env_bool("KILL_TERMINAL_ON_DETACH", False)
        self.kill_terminal_on_profile_purge = _env_bool("KILL_TERMINAL_ON_PROFILE_PURGE", True)

        # SaaS: prepare_account does not open MT5 by default; set PREPARE_ACCOUNT_LEGACY_MT5=1 to restore old spawn.
        self.prepare_account_legacy_mt5 = _env_bool("PREPARE_ACCOUNT_LEGACY_MT5", False)

        self.spider_root = Path(_env("SPIDER_ROOT", r"C:\he_thong_spider\spider\spider")).resolve()

        app_dir = Path(__file__).resolve().parents[1]
        project_root = Path(__file__).resolve().parents[2]

        env_storage = _env("RUNNER_STORAGE_DIR")
        self.storage_dir = Path(env_storage).resolve() if env_storage else (app_dir / "storage").resolve()
        self.storage_dir.mkdir(parents=True, exist_ok=True)

        (self.storage_dir / "pending_jobs").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "active_jobs").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "warm_inbox").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "prepared_inbox").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "detach_signals").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "detach_ack").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "slot_unhealthy").mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "warm_registry").mkdir(parents=True, exist_ok=True)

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

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "backend_url": self.backend_url,
            "redis_url": self.redis_url,
            "command_stream_key": self.command_stream_key,
            "node_command_stream": self.node_command_stream,
            "event_stream_key": self.event_stream_key,
            "max_slots": self.max_slots,
            "warm_pool_size": self.warm_pool_size,
            "mt5_instances_dir": self.mt5_instances_dir,
            "templates_root": self.templates_root,
            "heartbeat_sec": self.heartbeat_sec,
            "worker_telemetry_sec": self.worker_telemetry_sec,
            "mt5_boot_timeout_sec": self.mt5_boot_timeout_sec,
            "mt5_connect_timeout_sec": self.mt5_connect_timeout_sec,
            "prepared_session_ttl_sec": self.prepared_session_ttl_sec,
            "no_parking_mode": self.no_parking_mode,
            "disable_warm_standby": self.disable_warm_standby,
            "kill_terminal_on_stop": self.kill_terminal_on_stop,
            "kill_terminal_on_detach": self.kill_terminal_on_detach,
            "kill_terminal_on_profile_purge": self.kill_terminal_on_profile_purge,
            "prepare_account_legacy_mt5": self.prepare_account_legacy_mt5,
            "redis_role_enforce_master": self.redis_role_enforce_master,
            "redis_reconnect_abort_after": self.redis_reconnect_abort_after,
        }
