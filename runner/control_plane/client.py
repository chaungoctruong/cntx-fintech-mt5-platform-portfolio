from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any
from urllib import error, parse, request

from runner.app.shared.config import RunnerEnv
from runner.models.slot_contract import slot_contract_id
from runner.app.shared.runner_paths import canonical_broker_name
from runner.schemas.commands import (
    AccountCredentials,
    BotPackageSpec,
    CommandType,
    RiskPolicy,
    RunnerCommand,
    RuntimeLanguage,
)
from runner.schemas.events import EventType, RunnerEvent


def _string(value: Any) -> str:
    return str(value or "").strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = str(os.getenv(name, "true" if default else "false") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _strict_db_credential_source_enabled() -> bool:
    return _env_bool("RUNNER_STRICT_DB_CREDENTIAL_SOURCE", True)


def _valid_mt5_login(value: Any) -> bool:
    try:
        return int(_string(value)) > 0
    except Exception:
        return False


def _optional_int(value: Any) -> int | None:
    raw = _string(value)
    if not raw:
        return None
    if raw.isdigit():
        try:
            return int(raw)
        except Exception:
            return None
    return None


def _optional_identifier(value: Any) -> int | str | None:
    raw = _string(value)
    if not raw:
        return None
    parsed = _optional_int(raw)
    return parsed if parsed is not None else raw


def _iso_timestamp(value: Any) -> str:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except Exception:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _json_blob(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except Exception:
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _extract_payload(raw: dict[str, Any]) -> dict[str, Any]:
    for key in ("payload_json", "payload", "data"):
        payload = _json_blob(raw.get(key))
        if payload:
            return payload
    return {}


def _runtime_language(value: Any) -> RuntimeLanguage:
    raw = _string(value).lower()
    if raw in {"cpp", "c++"}:
        return RuntimeLanguage.CPP
    if raw == "adapter":
        return RuntimeLanguage.ADAPTER
    return RuntimeLanguage.PYTHON


def _runner_profile(value: Any) -> str:
    raw = _string(value).lower()
    return raw or "normal"


def _risk_policy(value: Any) -> RiskPolicy:
    blob = _json_blob(value)
    try:
        return RiskPolicy.model_validate(blob)
    except Exception:
        return RiskPolicy()


def _build_command_from_linux_row(raw: dict[str, Any]) -> RunnerCommand:
    payload = _extract_payload(raw)
    command_type = CommandType(_string(raw.get("command_type") or payload.get("command_type") or ""))
    account_id = _string(raw.get("account_id") or payload.get("account_id"))
    broker = _string(payload.get("broker") or raw.get("broker"))
    login = _string(payload.get("login"))
    server = _string(payload.get("server"))
    password = _string(payload.get("password"))

    bot = None
    if command_type == CommandType.START_BOT:
        bot = BotPackageSpec(
            bot_name=_string(payload.get("bot_name") or raw.get("bot_id") or raw.get("bot_code")),
            bot_version=_string(payload.get("bot_version")),
            runtime_language=_runtime_language(
                payload.get("runtime_language")
                or payload.get("language")
                or payload.get("runtime_lang")
            ),
            entrypoint=_string(payload.get("entrypoint") or payload.get("runtime_entry") or "main.py"),
            config_path=_string(payload.get("config_path") or payload.get("default_config_path")),
            profile_class=_runner_profile(payload.get("profile_class") or raw.get("profile_class")),
            strategy_tags=list(payload.get("strategy_tags") or []),
            resource_hints=dict(payload.get("resource_hints") or {}),
        )

    request_payload = dict(payload)
    if command_type == CommandType.START_BOT:
        request_payload = {}

    return RunnerCommand(
        command_type=command_type,
        account=AccountCredentials(
            account_id=account_id,
            login=login,
            password=password,
            server=server,
            broker=broker,
        ),
        deployment_id=_string(raw.get("deployment_id") or payload.get("deployment_id")),
        bot=bot,
        risk_policy=_risk_policy(payload.get("risk_policy")),
        payload=request_payload,
        strategy_params=dict(payload.get("config") or payload.get("strategy_params") or {}),
        broker_metadata={
            "bot_id": _string(raw.get("bot_id") or payload.get("bot_id")),
            "priority": raw.get("priority"),
            "sticky_reused": payload.get("sticky_reused"),
            "broker": broker,
        },
        runner_id=_string(raw.get("runner_id") or payload.get("runner_id")),
        runner_profile=_runner_profile(payload.get("profile_class") or raw.get("profile_class")),
        slot_id=slot_contract_id(raw.get("slot_id") or payload.get("slot_id")),
        trace_id=_string(raw.get("trace_id") or payload.get("trace_id")),
        command_id=_string(raw.get("command_id") or payload.get("command_id")),
    )


class LinuxBackendClient:
    def __init__(self, env: RunnerEnv) -> None:
        self._env = env

    @property
    def enabled(self) -> bool:
        return bool(self._env.backend_url)

    def _url(self, path: str) -> str:
        base = str(self._env.backend_url or "").rstrip("/")
        if not base:
            raise RuntimeError("backend_url_not_configured")
        return f"{base}/{str(path or '').lstrip('/')}"

    def _headers(self) -> dict[str, str]:
        # Public ingress currently rejects Python's default urllib user agent.
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "curl/8.7.1",
        }
        if self._env.backend_api_key:
            headers[self._env.backend_api_header_name] = self._env.backend_api_key
            if self._env.backend_auth_bearer_enabled:
                headers["Authorization"] = f"Bearer {self._env.backend_api_key}"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
        req = request.Request(
            self._url(path),
            data=body,
            headers=self._headers(),
            method=str(method or "GET").upper(),
        )
        timeout_value = max(0.5, float(timeout_sec if timeout_sec is not None else getattr(self._env, "backend_http_timeout_sec", 30.0) or 30.0))
        try:
            with request.urlopen(req, timeout=timeout_value) as resp:
                raw = resp.read().decode("utf-8")
                if not raw.strip():
                    return {}
                data = json.loads(raw)
                return data if isinstance(data, dict) else {"data": data}
        except error.HTTPError as exc:
            body_text = ""
            try:
                body_text = exc.read().decode("utf-8", errors="ignore")
            except Exception:
                body_text = ""
            raise RuntimeError(f"backend_http_{exc.code}:{body_text[:300]}") from exc
        except error.URLError as exc:
            raise RuntimeError(f"backend_unreachable:{exc.reason}") from exc

    def fetch_account_bundle(self, account_id: str, *, timeout_sec: float | None = None) -> dict[str, Any]:
        quoted = parse.quote(_string(account_id), safe="")
        return self._request(
            "GET",
            f"{self._env.backend_runner_api_prefix}/accounts/{quoted}/bundle",
            timeout_sec=timeout_sec,
        )

    def fetch_deployment_package(self, deployment_id: str) -> dict[str, Any]:
        quoted = parse.quote(_string(deployment_id), safe="")
        return self._request("GET", f"{self._env.backend_runner_api_prefix}/deployments/{quoted}/package")

    def fetch_command(self, command_id: str) -> dict[str, Any]:
        quoted = parse.quote(_string(command_id), safe="")
        return self._request("GET", f"{self._env.backend_runner_api_prefix}/commands/{quoted}")

    def fetch_runner_bootstrap(self) -> dict[str, Any]:
        return self._request("GET", f"{self._env.backend_runner_api_prefix}/bootstrap")

    def claim_command(
        self,
        *,
        runner_id: str,
        slot_id: str = "",
        command_types: list[str] | None = None,
        wait_timeout_sec: float = 10.0,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "runner_id": _string(runner_id),
            "wait_timeout_sec": max(0.0, float(wait_timeout_sec or 0.0)),
        }
        if slot_id:
            body["slot_id"] = slot_contract_id(slot_id)
        if command_types:
            body["command_types"] = [_string(item) for item in command_types if _string(item)]
        return self._request("POST", f"{self._env.backend_runner_api_prefix}/commands/claim", payload=body)

    def fetch_runner_readiness(self, runner_id: str, expected_bot: str | None = None) -> dict[str, Any]:
        quoted = parse.quote(_string(runner_id), safe="")
        path = f"/api/v2/system/runner-readiness/{quoted}"
        expected = _string(expected_bot)
        if expected:
            path = f"{path}?{parse.urlencode({'expected_bot': expected})}"
        return self._request("GET", path)

    def post_runner_registration(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request(
            "POST",
            f"{self._env.backend_runner_api_prefix}/register",
            payload=dict(payload or {}),
        )

    def post_command_delivery(self, command_id: str, status: str, *, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        quoted = parse.quote(_string(command_id), safe="")
        body = dict(payload or {})
        error_text = _string(body.pop("error_text", "") or body.pop("error", "") or body.pop("reason", ""))
        meta_payload = {
            k: v
            for k, v in body.items()
            if k not in {"runner_id", "slot_id"}
        }
        request_body = {
            "runner_id": _string(body.get("runner_id")),
            "slot_id": slot_contract_id(body.get("slot_id")),
            "delivery_status": _string(status),
            "error_text": error_text or None,
            "payload": meta_payload,
        }
        return self._request("POST", f"{self._env.backend_runner_api_prefix}/commands/{quoted}/delivery", payload=request_body)

    def post_account_verification_result(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request(
            "POST",
            f"{self._env.backend_runner_api_prefix}/account-verifications/result",
            payload=dict(payload or {}),
        )

    def post_event(self, event: RunnerEvent, *, timeout_sec: float | None = None) -> dict[str, Any]:
        account_id = _optional_identifier(event.account_id)
        deployment_id = _optional_identifier(event.deployment_id)
        if event.event_type == EventType.HEARTBEAT:
            payload = {
                "runner_id": event.runner_id,
                "payload": dict(event.payload or {}),
            }
            if event.slot_id:
                payload["slot_id"] = slot_contract_id(event.slot_id)
            if account_id is not None:
                payload["account_id"] = account_id
            if deployment_id is not None:
                payload["deployment_id"] = deployment_id
            if event.trace_id:
                payload["trace_id"] = event.trace_id
            return self._request(
                "POST",
                f"{self._env.backend_runner_api_prefix}/heartbeat",
                payload=payload,
                timeout_sec=timeout_sec,
            )
        payload = event.model_dump(mode="json")
        payload["created_at"] = _iso_timestamp(payload.get("created_at"))
        if account_id is not None:
            payload["account_id"] = account_id
        else:
            payload.pop("account_id", None)
        if deployment_id is not None:
            payload["deployment_id"] = deployment_id
        else:
            payload.pop("deployment_id", None)
        for key in ("command_id", "slot_id", "trace_id", "command_type", "state", "status", "reason", "error", "message"):
            if not _string(payload.get(key)):
                payload.pop(key, None)
        return self._request(
            "POST",
            f"{self._env.backend_runner_api_prefix}/events",
            payload=payload,
            timeout_sec=timeout_sec,
        )


def resolve_command_payload(raw: dict[str, Any], backend_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    merged = {}
    if isinstance(backend_payload, dict):
        nested = backend_payload.get("data")
        if isinstance(nested, dict):
            backend_payload = {**nested, **backend_payload}
        command_blob = backend_payload.get("command")
        if isinstance(command_blob, dict):
            merged.update(command_blob)
        else:
            merged.update(backend_payload)
    if isinstance(raw, dict):
        command_blob = raw.get("command")
        if isinstance(command_blob, dict):
            merged.update(command_blob)
        else:
            merged.update(raw)
    return merged


def resolve_runner_command(raw: dict[str, Any], backend_payload: dict[str, Any] | None = None) -> RunnerCommand:
    merged = resolve_command_payload(raw, backend_payload)
    try:
        return RunnerCommand.model_validate(merged)
    except Exception:
        return _build_command_from_linux_row(merged)


def hydrate_start_command(command: RunnerCommand, package_payload: dict[str, Any]) -> RunnerCommand:
    if command.command_type != CommandType.START_BOT:
        return command

    merged = command.to_payload()
    if isinstance(package_payload.get("data"), dict):
        package_payload = {**package_payload["data"], **package_payload}

    account = dict(package_payload.get("account") or {})
    binding = dict(package_payload.get("binding") or {})
    deployment = dict(package_payload.get("deployment") or {})
    bot_info = dict(package_payload.get("bot") or {})

    package_login = _string(account.get("login") or package_payload.get("login"))
    package_password = _string(account.get("password") or package_payload.get("password"))
    package_server = _string(account.get("server") or package_payload.get("server"))
    strict_credentials = _strict_db_credential_source_enabled()
    if strict_credentials and not (_valid_mt5_login(package_login) and package_password and package_server):
        raise RuntimeError("missing_runtime_credentials")

    account_broker = canonical_broker_name(
        broker=_string(account.get("broker") or command.account.broker),
        server=package_server,
    )
    merged["account"] = {
        "account_id": _string(account.get("account_id") or package_payload.get("account_id") or command.account_id),
        "login": package_login if strict_credentials else _string(package_login or command.account.login),
        "password": package_password if strict_credentials else _string(package_password or command.account.password),
        "server": package_server if strict_credentials else _string(package_server or command.account.server),
        "broker": account_broker,
    }
    merged["deployment_id"] = _string(deployment.get("deployment_id") or package_payload.get("deployment_id") or command.deployment_id)
    merged["runner_id"] = _string(binding.get("runner_id") or deployment.get("runner_id") or command.runner_id)
    command_slot_id = slot_contract_id(command.slot_id)
    package_slot_ids = [
        slot_contract_id(binding.get("slot_id")),
        slot_contract_id(deployment.get("slot_id")),
    ]
    if command_slot_id and any(slot_id and slot_id != command_slot_id for slot_id in package_slot_ids):
        raise RuntimeError("command_slot_mismatch")
    # The queued command is the scheduler decision for this execution attempt.
    # Package binding can lag behind during retries/reconciliation, so it must
    # not override an explicit command slot.
    merged["slot_id"] = slot_contract_id(command_slot_id or binding.get("slot_id") or deployment.get("slot_id"))
    merged["trace_id"] = _string(package_payload.get("trace_id") or deployment.get("trace_id") or command.trace_id)
    merged["runner_profile"] = _runner_profile(
        deployment.get("profile_class")
        or bot_info.get("profile_class")
        or command.runner_profile
    )
    merged["strategy_params"] = dict(deployment.get("config") or command.strategy_params or {})
    merged["broker_metadata"] = {
        **dict(command.broker_metadata or {}),
        "broker": account_broker,
        "binding_state": _string(binding.get("binding_state")),
        "bot_id": _string(bot_info.get("bot_id")),
        "source_path": _string(bot_info.get("source_path")),
        "runtime_env": dict(bot_info.get("runtime_env") or {}),
        "checksum": _string(bot_info.get("checksum")),
    }
    fallback_bot = command.bot
    fallback_strategy_tags = list(fallback_bot.strategy_tags or []) if fallback_bot else []
    package_strategy_tags = list(bot_info.get("strategy_tags") or [])
    fallback_resource_hints = dict(fallback_bot.resource_hints or {}) if fallback_bot else {}
    package_resource_hints = dict(bot_info.get("resource_hints") or {})
    merged["bot"] = {
        "bot_name": _string(bot_info.get("bot_name") or deployment.get("bot_name") or deployment.get("bot_code")),
        "bot_version": _string(bot_info.get("version") or (fallback_bot.bot_version if fallback_bot else "")),
        "runtime_language": _runtime_language(
            bot_info.get("language")
            or bot_info.get("runtime_language")
            or (fallback_bot.runtime_language.value if fallback_bot else "")
        ).value,
        "entrypoint": _string(bot_info.get("runtime_entry") or (fallback_bot.entrypoint if fallback_bot else "main.py")),
        "config_path": _string(bot_info.get("default_config_path") or (fallback_bot.config_path if fallback_bot else "")),
        "profile_class": _runner_profile(
            bot_info.get("profile_class")
            or deployment.get("profile_class")
            or (fallback_bot.profile_class.value if fallback_bot else "")
        ),
        "strategy_tags": package_strategy_tags or fallback_strategy_tags,
        "resource_hints": package_resource_hints or fallback_resource_hints,
    }
    return RunnerCommand.model_validate(merged)
