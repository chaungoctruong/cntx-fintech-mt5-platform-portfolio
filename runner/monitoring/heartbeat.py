from __future__ import annotations

import threading
import time
from typing import Any, Callable

from runner.control_plane.bot_catalog import bot_catalog_payload_fields
from runner.schemas.events import EventType, RunnerEvent


class HeartbeatAgent:
    def __init__(
        self,
        publisher,
        slot_manager,
        *,
        runner_id: str,
        interval_sec: float = 10.0,
        bot_catalog_provider: Callable[[], dict[str, Any]] | None = None,
        capability_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._publisher = publisher
        self._slot_manager = slot_manager
        self._runner_id = runner_id
        self._interval_sec = max(3.0, float(interval_sec))
        self._bot_catalog_provider = bot_catalog_provider
        self._capability_provider = capability_provider
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_scale_signature: tuple[bool, bool, bool, str] | None = None
        self._last_mt5_recovery_signature: tuple[int, int, int, int, int, int, tuple[str, ...]] | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="runner_heartbeat_agent")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            summary = self._slot_manager.metrics_snapshot()
            if self._bot_catalog_provider is not None:
                try:
                    summary = dict(summary)
                    summary.update(bot_catalog_payload_fields(self._bot_catalog_provider()))
                except Exception as exc:
                    summary = dict(summary)
                    summary["bot_catalog"] = {"source": "bot-trading", "count": 0, "error": str(exc)}
                    summary["available_bots"] = []
                    summary["available_bot_names"] = []
                    summary["bot_codes"] = []
                    summary["bot_names"] = []
            if self._capability_provider is not None:
                try:
                    summary = dict(summary)
                    caps = dict(self._capability_provider() or {})
                    capability_tags = list(caps.pop("capability_tags", []) or [])
                    summary.update(caps)
                    summary["capabilities"] = {
                        **dict(summary.get("capabilities") or {}),
                        **caps,
                    }
                    if capability_tags:
                        summary["capability_tags"] = list(dict.fromkeys([
                            *list(summary.get("capability_tags") or []),
                            *capability_tags,
                        ]))
                    for item in summary.get("slot_inventory") or []:
                        if isinstance(item, dict):
                            item.update(caps)
                            item["capabilities"] = {
                                **dict(item.get("capabilities") or {}),
                                **caps,
                            }
                            if capability_tags:
                                item["capability_tags"] = list(dict.fromkeys([
                                    *list(item.get("capability_tags") or []),
                                    *capability_tags,
                                ]))
                except Exception as exc:
                    summary = dict(summary)
                    summary["broker_capabilities_error"] = str(exc)
            self._publish_scale_vps_transition(summary)
            self._publish_mt5_recovery_transition(summary)
            self._publish_event(
                RunnerEvent(
                    event_type=EventType.HEARTBEAT,
                    runner_id=self._runner_id,
                    payload=summary,
                )
            )
            self._stop.wait(self._interval_sec)

    def _publish_event(self, event: RunnerEvent) -> None:
        publish_async = getattr(self._publisher, "publish_async", None)
        if callable(publish_async):
            publish_async(event)
            return
        self._publisher.publish(event)

    def _publish_scale_vps_transition(self, summary: dict) -> None:
        scale = dict(summary.get("scale_vps") or {})
        if not scale:
            return
        signature = (
            bool(scale.get("shift_to_other_vps")),
            bool(scale.get("accepting_new_accounts")),
            bool(scale.get("sticky_reuse_only")),
            str(scale.get("reason") or "").strip(),
        )
        if signature == self._last_scale_signature:
            return
        self._last_scale_signature = signature
        self._publish_event(
            RunnerEvent(
                event_type=EventType.RUNTIME_LOG,
                runner_id=self._runner_id,
                reason=str(scale.get("reason") or ""),
                message="scale_vps_state_changed",
                payload={
                    "scale_vps": scale,
                    "slots_total": summary.get("slots_total"),
                    "slots_active": summary.get("slots_active"),
                    "slots_ready": summary.get("slots_ready"),
                },
            )
        )

    def _publish_mt5_recovery_transition(self, summary: dict) -> None:
        recovery = dict(summary.get("mt5_recovery") or {})
        if not recovery:
            return
        problem_slots = tuple(
            str(item.get("slot_id") or "").strip()
            for item in list(recovery.get("problem_slots") or [])
            if str(item.get("slot_id") or "").strip()
        )
        signature = (
            int(recovery.get("healthy_slots") or 0),
            int(recovery.get("degraded_slots") or 0),
            int(recovery.get("broken_slots") or 0),
            int(recovery.get("recovering_slots") or 0),
            int(recovery.get("failed_slots") or 0),
            int(recovery.get("retry_pending_slots") or 0),
            problem_slots,
        )
        if signature == self._last_mt5_recovery_signature:
            return
        self._last_mt5_recovery_signature = signature
        self._publish_event(
            RunnerEvent(
                event_type=EventType.RUNTIME_LOG,
                runner_id=self._runner_id,
                reason="mt5_recovery_state_changed",
                message="mt5_recovery_state_changed",
                payload={
                    "mt5_recovery": recovery,
                    "slots_total": summary.get("slots_total"),
                    "slots_active": summary.get("slots_active"),
                    "slots_broken": summary.get("slots_broken"),
                },
            )
        )
