from __future__ import annotations

import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runner.app.shared.config import find_project_root
from runner.schemas.bot_runtime_classifier import BotRuntimeKind, classify_bot_runtime


@dataclass(frozen=True)
class DirectEASpec:
    package_dir: Path
    artifact_path: Path
    artifact_relative: str
    expert_startup_name: str
    preset_path: Path | None
    preset_file_name: str
    attach_symbol: str
    attach_period: str


def direct_ea_runtime_enabled(job: dict[str, Any]) -> bool:
    return classify_bot_runtime(job).kind is BotRuntimeKind.MT5_EA_RUNTIME


def direct_ea_runtime_allowed() -> bool:
    return str(os.getenv("RUNNER_DIRECT_EA_RUNTIME_ENABLED") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def resolve_direct_ea_spec(job: dict[str, Any]) -> DirectEASpec:
    ea = _merged_ea_metadata(job)
    package_dir = _resolve_package_dir(job)
    artifact_text = _first_text(
        ea.get("artifact_path"),
        ea.get("ex5_path"),
        job.get("entrypoint"),
    )
    if not artifact_text:
        raise RuntimeError("direct_ea_artifact_missing")
    if Path(artifact_text).suffix.lower() != ".ex5":
        raise RuntimeError("direct_ea_artifact_must_be_ex5")
    artifact_path = _resolve_package_file(package_dir, artifact_text)
    if not artifact_path.is_file():
        raise FileNotFoundError(f"direct_ea_artifact_missing: {artifact_path}")

    artifact_relative = _artifact_relative_to_experts(artifact_text, ea)
    expert_startup_name = str(Path(artifact_relative).with_suffix("")).replace("/", "\\")
    if not expert_startup_name:
        raise RuntimeError("direct_ea_expert_name_missing")

    preset_path: Path | None = None
    preset_file_name = ""
    preset_text = _first_text(ea.get("preset_template_path"), ea.get("preset_path"))
    if preset_text:
        preset_path = _resolve_package_file(package_dir, preset_text)
        if preset_path.suffix.lower() != ".set":
            raise RuntimeError("direct_ea_preset_must_be_set")
        if not preset_path.is_file():
            raise FileNotFoundError(f"direct_ea_preset_missing: {preset_path}")
        preset_file_name = _safe_file_stem(Path(expert_startup_name).name) + ".set"

    attach_symbol = _resolve_attach_symbol(job, ea)
    if not attach_symbol:
        raise RuntimeError("direct_ea_missing_attach_symbol")
    attach_period = _resolve_attach_period(job, ea)

    return DirectEASpec(
        package_dir=package_dir,
        artifact_path=artifact_path,
        artifact_relative=artifact_relative,
        expert_startup_name=expert_startup_name,
        preset_path=preset_path,
        preset_file_name=preset_file_name,
        attach_symbol=attach_symbol,
        attach_period=attach_period,
    )


def prepare_direct_ea_slot(
    *,
    slot_dir: str,
    config_path: str,
    job: dict[str, Any],
    log,
) -> dict[str, str]:
    spec = resolve_direct_ea_spec(job)
    slot = Path(slot_dir).resolve()
    target_ex5 = _safe_join(slot / "MQL5" / "Experts", spec.artifact_relative)
    target_ex5.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(spec.artifact_path, target_ex5)

    target_mq5 = target_ex5.with_suffix(".mq5")
    if target_mq5.exists():
        target_mq5.unlink()
        log.info("[DIRECT_EA] removed runtime mq5 source target=%s", target_mq5)

    preset_target = None
    if spec.preset_path is not None and spec.preset_file_name:
        preset_target = slot / "MQL5" / "Presets" / spec.preset_file_name
        preset_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(spec.preset_path, preset_target)

    _upsert_startup_config(
        Path(config_path).resolve(),
        expert_name=spec.expert_startup_name,
        preset_file=spec.preset_file_name,
        symbol=spec.attach_symbol,
        period=spec.attach_period,
    )
    seen_terminal_ini: set[str] = set()
    for terminal_ini in (slot / "Config" / "terminal.ini", slot / "config" / "terminal.ini"):
        key = str(terminal_ini).lower()
        if key not in seen_terminal_ini:
            seen_terminal_ini.add(key)
            _upsert_terminal_experts_enabled(terminal_ini)

    context_path = _write_runtime_context(slot, job, spec)
    result = {
        "mode": "direct_mt5_ea",
        "package_dir": str(spec.package_dir),
        "artifact_source": str(spec.artifact_path),
        "artifact_target": str(target_ex5),
        "expert": spec.expert_startup_name,
        "attach_symbol": spec.attach_symbol,
        "attach_period": spec.attach_period,
        "runtime_context_path": str(context_path),
    }
    if preset_target is not None:
        result["preset_target"] = str(preset_target)
        result["preset_file"] = spec.preset_file_name
    log.info(
        "[DIRECT_EA] prepared slot_dir=%s bot_code=%s expert=%s symbol=%s period=%s artifact=%s preset=%s config=%s",
        slot,
        job.get("bot_code") or job.get("strategy_id"),
        spec.expert_startup_name,
        spec.attach_symbol,
        spec.attach_period,
        target_ex5,
        preset_target or "",
        config_path,
    )
    return result


def _merged_ea_metadata(job: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for source in (
        job.get("resource_hints"),
        job.get("broker_metadata"),
        job.get("strategy_params"),
        job.get("payload"),
        job,
    ):
        data = dict(source or {}) if isinstance(source, dict) else {}
        ea = data.get("ea")
        if isinstance(ea, dict):
            merged.update(ea)
    return merged


def _resolve_package_dir(job: dict[str, Any]) -> Path:
    direct = _first_text(job.get("package_abs_dir"), job.get("package_path"))
    if direct:
        candidate = Path(direct).expanduser()
        if not candidate.is_absolute():
            candidate = find_project_root() / candidate
        candidate = candidate.resolve()
        if candidate.is_dir():
            return candidate

    package_dir_text = _first_text(job.get("package_dir"), job.get("bot_code"), job.get("strategy_id"))
    if package_dir_text:
        package_path = Path(package_dir_text).expanduser()
        if package_path.is_absolute():
            package_path = package_path.resolve()
            if package_path.is_dir():
                return package_path
    catalog_root_text = _first_text(job.get("catalog_root_path"), job.get("catalog_root"))
    roots = _candidate_catalog_roots(catalog_root_text)
    for root in roots:
        candidate = _safe_join(root, package_dir_text) if package_dir_text else root
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(f"direct_ea_package_missing: {package_dir_text or catalog_root_text or 'unknown'}")


def _candidate_catalog_roots(catalog_root_text: str) -> list[Path]:
    project_root = find_project_root()
    roots: list[Path] = []

    def add(value: str | Path) -> None:
        try:
            path = Path(value).expanduser()
            if not path.is_absolute():
                path = project_root / path
            resolved = path.resolve()
        except Exception:
            return
        key = str(resolved).casefold()
        if key not in {str(item).casefold() for item in roots}:
            roots.append(resolved)

    if catalog_root_text:
        add(catalog_root_text)
    for env_name in ("BOT_EA_ROOT", "BOT_TRADING_ROOT"):
        raw = str(os.getenv(env_name) or "").strip()
        if raw:
            add(raw)
    extra_roots = str(os.getenv("RUNNER_BOT_CATALOG_EXTRA_ROOTS") or "").replace(";", ",")
    for raw in extra_roots.split(","):
        raw = raw.strip()
        if raw:
            add(raw)
    add(project_root / "bot-ea")
    add(project_root / "bot-runner")
    return roots


def _resolve_package_file(package_dir: Path, value: str) -> Path:
    raw = Path(value).expanduser()
    if raw.is_absolute():
        resolved = raw.resolve()
        _assert_under(package_dir, resolved)
        return resolved
    return _safe_join(package_dir, value)


def _artifact_relative_to_experts(artifact_text: str, ea: dict[str, Any]) -> str:
    parts = [part for part in Path(artifact_text.replace("\\", "/")).parts if part not in {"", "."}]
    lower = [part.lower() for part in parts]
    if "experts" in lower:
        idx = lower.index("experts")
        tail = parts[idx + 1 :]
        if tail:
            return _clean_relative_path("/".join(tail))
    expert_name = _first_text(ea.get("expert_name"), Path(artifact_text).stem)
    if not expert_name:
        raise RuntimeError("direct_ea_expert_name_missing")
    return f"CNTX/{_safe_file_stem(expert_name)}.ex5"


def _resolve_attach_symbol(job: dict[str, Any], ea: dict[str, Any]) -> str:
    payload = dict(job.get("payload") or {})
    params = dict(job.get("strategy_params") or {})
    hints = dict(job.get("resource_hints") or {})
    return _first_text(
        payload.get("attach_symbol"),
        params.get("attach_symbol"),
        payload.get("symbol"),
        params.get("symbol"),
        job.get("symbol"),
        hints.get("default_symbol"),
        hints.get("symbol"),
        ea.get("chart_symbol"),
        os.getenv("RUNNER_DIRECT_EA_ATTACH_SYMBOL"),
    )


def _resolve_attach_period(job: dict[str, Any], ea: dict[str, Any]) -> str:
    payload = dict(job.get("payload") or {})
    params = dict(job.get("strategy_params") or {})
    return _first_text(
        payload.get("attach_period"),
        payload.get("period"),
        payload.get("timeframe"),
        params.get("attach_period"),
        params.get("period"),
        params.get("timeframe"),
        ea.get("chart_timeframe_default"),
        os.getenv("RUNNER_DIRECT_EA_ATTACH_PERIOD"),
        "M1",
    )


def _write_runtime_context(slot: Path, job: dict[str, Any], spec: DirectEASpec) -> Path:
    bot_code = _safe_file_stem(_first_text(job.get("bot_code"), job.get("strategy_id"), "bot"))
    deployment_id = _safe_file_stem(_first_text(job.get("deployment_id"), "deployment"))
    context_dir = slot / "MQL5" / "Files" / "CNTXRuntime" / bot_code
    context_dir.mkdir(parents=True, exist_ok=True)
    context_path = context_dir / f"{deployment_id}.json"
    payload = {
        "mode": "direct_mt5_ea",
        "updated_at": time.time(),
        "bot_code": job.get("bot_code") or job.get("strategy_id"),
        "bot_version": job.get("bot_version"),
        "deployment_id": job.get("deployment_id"),
        "account_id": job.get("account_id"),
        "account_login": job.get("account_login") or job.get("login"),
        "account_server": job.get("account_server") or job.get("server"),
        "slot_id": job.get("slot_id"),
        "runner_id": job.get("runner_id") or job.get("node_id"),
        "trace_id": job.get("trace_id"),
        "cmd_id": job.get("cmd_id"),
        "expert": spec.expert_startup_name,
        "attach_symbol": spec.attach_symbol,
        "attach_period": spec.attach_period,
        "strategy_params": job.get("strategy_params") or {},
        "payload": _scrub_payload(job.get("payload") or {}),
    }
    tmp = context_path.with_suffix(context_path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(context_path))
    return context_path


def _scrub_payload(value: Any) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in {"password", "account_password", "secret", "token", "api_key"}:
                result[key] = "***redacted***"
            else:
                result[key] = _scrub_payload(item)
        return result
    if isinstance(value, list):
        return [_scrub_payload(item) for item in value]
    return value


def _upsert_startup_config(
    config_path: Path,
    *,
    expert_name: str,
    preset_file: str,
    symbol: str,
    period: str,
) -> None:
    text = _read_text_auto(config_path) if config_path.is_file() else ""
    text = text.replace("\x00", "")
    text = re.sub(r"(?ims)^\[Start\]\s*.*?(?=^\[|\Z)", "", text).rstrip()
    text = re.sub(r"(?ims)^\[StartUp\]\s*.*?(?=^\[|\Z)", "", text).rstrip()
    text = _upsert_experts_section(text)
    startup_lines = [
        "",
        "",
        "[Start]",
        "Experts=1",
        "Onboarding=0",
        "Template=0",
        "",
        "[StartUp]",
        f"Expert={expert_name}",
    ]
    if preset_file:
        startup_lines.append(f"ExpertParameters={preset_file}")
    startup_lines.extend([f"Symbol={symbol}", f"Period={period}", ""])
    _write_utf16(config_path, text + "\r\n".join(startup_lines))


def _upsert_terminal_experts_enabled(terminal_ini: Path) -> None:
    text = _read_text_auto(terminal_ini) if terminal_ini.is_file() else ""
    text = text.replace("\x00", "")
    text = re.sub(r"(?ims)^\[Start\]\s*.*?(?=^\[|\Z)", "", text).rstrip()
    text = re.sub(r"(?ims)^\[Experts\]\s*.*?(?=^\[|\Z)", "", text).rstrip()
    enabled = (
        "\r\n\r\n[Start]\r\n"
        "Experts=1\r\n"
        "Onboarding=0\r\n"
        "Template=0\r\n"
        "\r\n[Experts]\r\n"
        "Enabled=1\r\n"
        "ExpertsEnable=1\r\n"
        "AllowLiveTrading=1\r\n"
        "AllowDllImport=0\r\n"
        "AllowConfirms=0\r\n"
        "Account=0\r\n"
        "Profile=0\r\n"
    )
    _write_utf16(terminal_ini, text + enabled)


def _upsert_experts_section(text: str) -> str:
    replacements = {
        "Enabled": "1",
        "ExpertsEnable": "1",
        "AllowLiveTrading": "1",
        "AllowDllImport": "0",
        "AllowConfirms": "0",
        "Account": "0",
        "Profile": "0",
    }
    if "[Experts]" not in text:
        lines = ["", "", "[Experts]"] + [f"{key}={value}" for key, value in replacements.items()]
        return text + "\r\n".join(lines) + "\r\n"
    for key, value in replacements.items():
        if re.search(rf"(?im)^{key}\s*=", text):
            text = re.sub(rf"(?im)^{key}\s*=\s*.*$", f"{key}={value}", text)
        else:
            text += f"\r\n{key}={value}"
    return text


def _read_text_auto(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return ""
    for enc in ("utf-16le", "utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore")


def _write_utf16(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-16le", newline="") as fp:
        fp.write(text.replace("\n", "\r\n").replace("\r\r\n", "\r\n"))
    os.replace(str(tmp), str(path))


def _safe_join(base: Path, relative: str) -> Path:
    base_resolved = base.resolve()
    rel = _clean_relative_path(relative)
    candidate = (base_resolved / rel).resolve()
    _assert_under(base_resolved, candidate)
    return candidate


def _assert_under(base: Path, candidate: Path) -> None:
    try:
        candidate.relative_to(base.resolve())
    except ValueError as exc:
        raise RuntimeError(f"direct_ea_path_outside_package: {candidate}") from exc


def _clean_relative_path(value: str) -> str:
    text = str(value or "").replace("\\", "/").strip().lstrip("/")
    path = Path(text)
    if path.is_absolute() or any(part == ".." for part in path.parts):
        raise RuntimeError(f"direct_ea_invalid_relative_path: {value}")
    return "/".join(part for part in path.parts if part not in {"", "."})


def _safe_file_stem(value: str) -> str:
    text = Path(str(value or "").replace("\\", "/")).stem or "ea"
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("._") or "ea"


def _first_text(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""
