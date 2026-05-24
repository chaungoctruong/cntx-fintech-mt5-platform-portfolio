from __future__ import annotations

import json
import logging
import platform
import threading
import time
from typing import Any, Iterable

from runner.app.shared.broker_routing import broker_capabilities_payload, broker_capability_tags
from runner._version import runner_version_info
from runner.control_plane.bot_catalog import bot_catalog_payload_fields, discover_bot_catalogs
from runner.models.slot_contract import slot_contract_id, slot_control_plane_state, slot_inventory_entry
from runner.models.slot_runtime import RunnerProfileClass, SlotRuntimeRecord, runner_profile_supports

log = logging.getLogger("runner.control_plane.registration")

_PROFILE_ORDER = (
    RunnerProfileClass.LIGHT,
    RunnerProfileClass.NORMAL,
    RunnerProfileClass.HEAVY,
)


def _supported_profiles(runner_profile: str) -> list[str]:
    raw = str(runner_profile or RunnerProfileClass.NORMAL).strip().lower()
    return [profile.value for profile in _PROFILE_ORDER if runner_profile_supports(profile.value, raw)]


def _runner_status(scale_vps: dict[str, Any]) -> str:
    if not bool(scale_vps.get("accepting_new_accounts", True)):
        return "draining"
    return "online"


def _slot_registration(record: SlotRuntimeRecord, *, env, runner_profile: str, now: float) -> dict[str, Any]:
    inventory = slot_inventory_entry(
        record,
        now=now,
        require_resident_worker_for_start=bool(getattr(env, "require_resident_worker_for_start", True)),
        resident_worker_freshness_sec=float(getattr(env, "resident_worker_freshness_sec", 120.0) or 0.0),
        clean_slot_start_allowed=bool(getattr(env, "clean_slot_runtime_enabled", False)),
    )
    status = inventory["control_plane_state"]
    # Older schedulers may only look at the slot status. If a free slot is not
    # eligible for Python/MT5 START_BOT, do not advertise it as ready.
    if (
        status == "ready"
        and not bool(inventory["start_eligible"])
        and not inventory["sticky_account_id"]
        and not inventory["has_binding"]
    ):
        status = "degraded"
    metadata = {
        "storage_slot_id": inventory["storage_slot_id"],
        "runner_state": inventory["runner_state"],
        "control_plane_state": inventory["control_plane_state"],
        "raw_control_plane_state": inventory.get("raw_control_plane_state"),
        "registration_status": status,
        "state_version": inventory["state_version"],
        "observed_at": now,
        "updated_at": inventory["updated_at"],
        "active_account_id": inventory["active_account_id"],
        "available_for_new_account": inventory["available_for_new_account"],
        "start_eligible": inventory["start_eligible"],
        "start_eligible_scope": inventory.get("start_eligible_scope"),
        "start_eligible_account_id": inventory.get("start_eligible_account_id"),
        "start_eligible_deployment_id": inventory.get("start_eligible_deployment_id"),
        "start_block_reason": inventory["start_block_reason"],
        "raw_start_block_reason": inventory.get("raw_start_block_reason"),
        "supported_runtime_adapters": inventory["supported_runtime_adapters"],
        "ipc_ready": inventory["ipc_ready"],
        "requires_ipc_ready_before_start": inventory["requires_ipc_ready_before_start"],
        "login_slot_reserved": inventory.get("login_slot_reserved"),
        "login_slot_status": inventory.get("login_slot_status"),
        "login_slot_claimable": inventory.get("login_slot_claimable"),
        "login_slot_account_id": inventory.get("login_slot_account_id"),
        "login_slot_deployment_id": inventory.get("login_slot_deployment_id"),
        "login_slot_ttl_sec": inventory.get("login_slot_ttl_sec"),
        "login_slot_prepared_at": inventory.get("login_slot_prepared_at"),
        "login_slot_expires_at": inventory.get("login_slot_expires_at"),
        "login_reservation_id": inventory.get("login_reservation_id"),
        "reservation_id": inventory.get("reservation_id"),
        "binding_id": inventory.get("binding_id"),
        "resident_worker_owner": inventory["resident_worker_owner"],
        "resident_worker_status": inventory["resident_worker_status"],
    }
    if inventory.get("sticky_account_id"):
        metadata["sticky_account_id"] = inventory["sticky_account_id"]
    if inventory.get("account_id"):
        metadata["account_id"] = inventory["account_id"]
    if inventory.get("deployment_id"):
        metadata["deployment_id"] = inventory["deployment_id"]
    if inventory.get("mt5_liveness_state"):
        metadata["mt5_liveness_state"] = inventory["mt5_liveness_state"]
    if inventory.get("mt5_liveness_original_state"):
        metadata["mt5_liveness_original_state"] = inventory["mt5_liveness_original_state"]
    if inventory.get("mt5_liveness_original_reason"):
        metadata["mt5_liveness_original_reason"] = inventory["mt5_liveness_original_reason"]
    if inventory.get("mt5_recovery_status"):
        metadata["mt5_recovery_status"] = inventory["mt5_recovery_status"]
    if inventory.get("mt5_last_recovery_error"):
        metadata["mt5_last_recovery_error"] = inventory["mt5_last_recovery_error"]
    return {
        "slot_id": slot_contract_id(record.slot_id),
        "status": status,
        "allowed_profile_classes": _supported_profiles(runner_profile),
        "metadata": metadata,
    }


def build_runner_registration_payload(
    *,
    env,
    runner_id: str,
    runner_profile: str,
    records: Iterable[SlotRuntimeRecord],
    scale_vps: dict[str, Any] | None = None,
) -> dict[str, Any]:
    observed_at = time.time()
    scale = dict(scale_vps or {})
    slots = [
        _slot_registration(record, env=env, runner_profile=runner_profile, now=observed_at)
        for record in records
    ]
    version = runner_version_info()
    bot_catalog = discover_bot_catalogs(
        getattr(env, "bot_catalog_roots", getattr(env, "bot_trading_root", "")),
        enabled=bool(getattr(env, "runner_bot_catalog_enabled", True)),
        excluded_bots=getattr(env, "runner_bot_catalog_excluded_bots", []),
    )
    catalog_fields = bot_catalog_payload_fields(bot_catalog)
    broker_caps = broker_capabilities_payload(env)
    capabilities = {
        "control_plane_consumer_count": int(env.control_plane_consumer_count),
        "heartbeat_sec": int(env.heartbeat_sec),
        "mt5_auto_recovery_enabled": bool(env.mt5_auto_recovery_enabled),
        "bot_snapshot_sec": float(env.bot_snapshot_sec),
        "max_slots": int(env.max_slots),
        "scale_vps": scale,
        "runner_version": version["runner_version"],
        "runner_git_sha": version["runner_git_sha"],
        "runner_build_time": version["runner_build_time"],
        **catalog_fields,
        **broker_caps,
    }
    capability_tags = list(dict.fromkeys([
        "windows",
        "runner-cluster",
        "mt5",
        "python",
        "watchdog",
        f"profile:{str(runner_profile or '').lower()}",
        f"version:{version['runner_version']}",
        *broker_capability_tags(env),
    ]))
    for slot in slots:
        metadata = dict(slot.get("metadata") or {})
        metadata.update(broker_caps)
        slot["metadata"] = metadata
    return {
        "runner_id": runner_id,
        "label": str(env.runner_label or runner_id),
        "host": str(env.runner_host or platform.node() or runner_id),
        "status": _runner_status(scale),
        "supported_profiles": _supported_profiles(runner_profile),
        **catalog_fields,
        "capability_tags": capability_tags,
        "capabilities": capabilities,
        "max_slots": int(env.max_slots),
        "slots": slots,
        "version": version,
    }


def _registration_signature_payload(payload: dict[str, Any]) -> dict[str, Any]:
    stable = dict(payload)
    slots: list[dict[str, Any]] = []
    for slot in list(payload.get("slots") or []):
        slot_copy = dict(slot or {})
        metadata = dict(slot_copy.get("metadata") or {})
        metadata.pop("observed_at", None)
        slot_copy["metadata"] = metadata
        slots.append(slot_copy)
    stable["slots"] = slots
    return stable


class RunnerRegistrationAgent:
    def __init__(
        self,
        env,
        backend_client,
        slot_manager,
        *,
        runner_id: str,
        runner_profile: str,
        interval_sec: float | None = None,
    ) -> None:
        self._env = env
        self._backend_client = backend_client
        self._slot_manager = slot_manager
        self._runner_id = runner_id
        self._runner_profile = runner_profile
        self._interval_sec = max(10.0, float(interval_sec or env.runner_registration_interval_sec))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_signature = ""

    def start(self) -> None:
        if not bool(self._env.runner_registration_enabled):
            return
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="runner_registration_agent")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def sync_once(self, *, force: bool = False) -> dict[str, Any] | None:
        if not bool(self._env.runner_registration_enabled):
            return None
        if not getattr(self._backend_client, "enabled", False):
            return None
        payload = build_runner_registration_payload(
            env=self._env,
            runner_id=self._runner_id,
            runner_profile=self._runner_profile,
            records=self._slot_manager.list_records(),
            scale_vps=dict(self._slot_manager.metrics_snapshot().get("scale_vps") or {}),
        )
        signature = json.dumps(_registration_signature_payload(payload), sort_keys=True, separators=(",", ":"))
        if not force and signature == self._last_signature:
            return None
        response = self._backend_client.post_runner_registration(payload)
        self._last_signature = signature
        log.info("runner registration synced runner_id=%s slots=%s", self._runner_id, len(payload.get("slots") or []))
        return response

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.sync_once()
            except Exception as exc:
                log.warning("runner registration sync failed runner_id=%s err=%s", self._runner_id, exc)
            self._stop.wait(self._interval_sec)
