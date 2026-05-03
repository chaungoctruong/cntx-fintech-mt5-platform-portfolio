from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner.app.orchestrator.process_manager import ProcessManager
from runner.app.shared.config import RunnerEnv, load_env
from runner.models.slot_runtime import RunnerProfileClass, SlotRuntimeRecord, SlotState
from runner.runtime_launcher.launcher import RuntimeLauncher
from runner.schemas.commands import (
    AccountCredentials,
    BotPackageSpec,
    CommandType,
    RiskPolicy,
    RunnerCommand,
    RuntimeLanguage,
)


DEFAULT_LOGIN = "463298561"
DEFAULT_SERVER = "Exness-MT5Trial17"
SYMBOL = "XAUUSDm"
SLOTS_ROOT = Path(r"C:\hatang\engineer\slots")
SOURCE_ROOT = Path(r"C:\hatang\bot-trading\GsAlgo")
PYTHON_EXE = Path(r"C:\hatang\bot-trading\.venv\Scripts\python.exe")


class _Logger:
    def info(self, message: str, *args, **kwargs) -> None:
        self._print("info", message, *args)

    def warning(self, message: str, *args, **kwargs) -> None:
        self._print("warning", message, *args)

    def error(self, message: str, *args, **kwargs) -> None:
        self._print("error", message, *args)

    def debug(self, message: str, *args, **kwargs) -> None:
        self._print("debug", message, *args)

    def exception(self, message: str, *args, **kwargs) -> None:
        self._print("exception", message, *args)

    @staticmethod
    def _print(level: str, message: str, *args) -> None:
        try:
            text = message % args if args else message
        except Exception:
            text = message
        print(json.dumps({"level": level, "message": text}, ensure_ascii=True), flush=True)


def _slot_terminal_path(slot_id: str) -> Path:
    if not re.fullmatch(r"slot_\d{2}", slot_id):
        raise ValueError(f"invalid_slot_id:{slot_id}")
    path = (SLOTS_ROOT / slot_id / "terminal64.exe").resolve()
    expected_root = SLOTS_ROOT.resolve()
    if expected_root not in path.parents:
        raise ValueError(f"slot_path_outside_root:{path}")
    return path


def _read_slot_config(terminal_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for config_path in (terminal_path.parent / "Config" / "config.ini", terminal_path.parent / "config" / "config.ini"):
        if not config_path.is_file():
            continue
        raw = config_path.read_bytes()
        for encoding in ("utf-16le", "utf-8-sig", "utf-8"):
            text = raw.decode(encoding, errors="ignore")
            for key in ("Login", "Password", "Server"):
                match = re.search(rf"(?im)^{key}=(.+)$", text)
                if match:
                    values[key.lower()] = match.group(1).strip()
            if values:
                return values
    return values


def _resolve_password(args: argparse.Namespace, slot_config: dict[str, str]) -> tuple[str, str]:
    env_names = []
    if args.password_env:
        env_names.append(args.password_env)
    env_names.extend(["DEMO_MT5_PASSWORD", "MT5_DEMO_PASSWORD", "SMOKE_MT5_PASSWORD"])
    for name in env_names:
        value = os.getenv(name)
        if value:
            return value, f"env:{name}"
    if args.password:
        return args.password, "cli"
    if slot_config.get("password"):
        return slot_config["password"], "slot_config"
    raise RuntimeError(f"password_not_found:{args.slot_id}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--slot-id", required=True)
    parser.add_argument("--observe-label", default="")
    parser.add_argument("--login")
    parser.add_argument("--server")
    parser.add_argument("--password")
    parser.add_argument("--password-env", default="DEMO_MT5_PASSWORD")
    args = parser.parse_args()

    slot_id = args.slot_id
    terminal_path = _slot_terminal_path(slot_id)
    slot_config = _read_slot_config(terminal_path)
    login = str(args.login or slot_config.get("login") or DEFAULT_LOGIN).strip()
    server = str(args.server or slot_config.get("server") or DEFAULT_SERVER).strip()

    root = Path(__file__).resolve().parents[1]
    os.environ.setdefault("PROJECT_ROOT", str(root))
    os.environ.setdefault("BOT_RUNTIME_DRY_RUN", "true")
    os.environ.setdefault("ALLOW_ORDER_SEND", "false")
    os.environ.setdefault("RUNNER_GSALGO_SOURCE_ROOT", str(SOURCE_ROOT))
    os.environ.setdefault("RUNNER_GSALGO_PYTHON", str(PYTHON_EXE))
    os.environ.setdefault("MT5_BOOT_TIMEOUT_SEC", "20")
    os.environ.setdefault("MT5_LOGIN_TIMEOUT_SEC", "20")
    os.environ.setdefault("MT5_CONNECT_TIMEOUT_SEC", "20")
    os.environ.setdefault("HOT_SWAP_ZERO_DISK", "1")
    os.environ.setdefault("STRATEGY_DETACH_JOIN_TIMEOUT_SEC", "10")
    os.environ.setdefault("BOT_HEARTBEAT_SEC", "30")

    load_env()
    env = RunnerEnv()
    if not terminal_path.is_file():
        raise RuntimeError(f"terminal_missing:{terminal_path}")
    if not SOURCE_ROOT.is_dir():
        raise RuntimeError(f"source_root_missing:{SOURCE_ROOT}")
    if not PYTHON_EXE.is_file():
        raise RuntimeError(f"python_missing:{PYTHON_EXE}")

    password, password_source = _resolve_password(args, slot_config)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    compact_slot = slot_id.replace("_", "")
    deployment_id = f"dryrun-{compact_slot}-{stamp}"
    account_id = f"demo_{slot_id}_{login}"
    command_id = f"cmd-{deployment_id}-{uuid4().hex[:8]}"
    trace_id = f"trace-{deployment_id}-{uuid4().hex[:8]}"

    command = RunnerCommand(
        command_type=CommandType.START_BOT,
        account=AccountCredentials(
            account_id=account_id,
            login=login,
            password=password,
            server=server,
            broker="Exness",
        ),
        deployment_id=deployment_id,
        bot=BotPackageSpec(
            bot_name="gsalgo_mt5_bot",
            bot_version="v0.1.2",
            runtime_language=RuntimeLanguage.PYTHON,
            entrypoint="runner://runner-win-01/GsAlgo/bot.py",
            profile_class=RunnerProfileClass.NORMAL,
            strategy_tags=["xauusd", "dry_run", slot_id],
            resource_hints={
                "runtime_adapter": "gsalgo",
                "source_root": "runner://runner-win-01/GsAlgo",
                "python": str(PYTHON_EXE),
            },
        ),
        risk_policy=RiskPolicy(),
        payload={
            "symbol": SYMBOL,
            "warmup_bars": 500,
            "poll_seconds": 2,
            "trade_qty": 0.01,
            "runtime_adapter": "gsalgo",
            "source_root": "runner://runner-win-01/GsAlgo",
            "python": str(PYTHON_EXE),
            "dry_run": True,
            "allow_order_send": False,
        },
        strategy_params={
            "symbol": SYMBOL,
            "warmup_bars": 500,
            "poll_seconds": 2,
            "trade_qty": 0.01,
        },
        broker_metadata={
            "forced_slot_id": slot_id,
            "dry_run": True,
            "allow_order_send": False,
            "purpose": f"{slot_id}_gsalgo_runtime_dry_run",
            "observe_label": args.observe_label,
        },
        runner_id=env.node_id,
        slot_id=slot_id,
        trace_id=trace_id,
        command_id=command_id,
        requested_at=time.time(),
    )

    record = SlotRuntimeRecord(
        slot_id=slot_id,
        runner_id=env.node_id,
        runner_profile=RunnerProfileClass.NORMAL.value,
        state=SlotState.READY,
        terminal_path=str(terminal_path),
    )

    log = _Logger()
    process_manager = ProcessManager(env, log)
    launcher = RuntimeLauncher(env, process_manager, log)
    profile_id = command.profile_id
    active_job_path = env.active_jobs_dir().resolve() / f"{profile_id}.json"
    if active_job_path.exists():
        raise RuntimeError(f"active_job_already_exists:{active_job_path}")

    payload = launcher.build_job_payload(command, record, attach_existing_terminal=True)
    payload["runtime_state"] = f"queued_{slot_id}_dry_run"
    payload["demo_forced_slot_id"] = slot_id
    payload["dry_run"] = True
    payload["allow_order_send"] = False
    launcher.save_active_job(profile_id, payload)
    launch = launcher._spawn_runtime_from_payload(
        payload=payload,
        record=record,
        path=active_job_path,
        attached_terminal=True,
    )

    config_path = ""
    external = payload.get("external_bot_runtime")
    if isinstance(external, dict):
        config_path = str(external.get("config_path") or "")

    print(
        json.dumps(
            {
                "slot_id": slot_id,
                "deployment_id": deployment_id,
                "account_id": account_id,
                "selected_login": login,
                "selected_server": server,
                "password_present": bool(password),
                "password_source": password_source,
                "command_id": command_id,
                "trace_id": trace_id,
                "worker_pid": launch.worker_pid,
                "terminal_path": str(terminal_path),
                "active_job_path": str(active_job_path),
                "gsalgo_config_path": config_path,
                "source_root": str(SOURCE_ROOT),
                "python": str(PYTHON_EXE),
                "dry_run": True,
                "allow_order_send": False,
                "symbol": SYMBOL,
            },
            ensure_ascii=True,
        ),
        flush=True,
    )
    return 0 if launch.worker_pid else 1


if __name__ == "__main__":
    raise SystemExit(main())
