from __future__ import annotations

from runner.models.slot_runtime import SlotState


class LogMetricsCollector:
    def collect(self, records) -> dict[str, int]:
        counts = {
            "slots_total": 0,
            "slots_active": 0,
            "slots_degraded": 0,
            "slots_broken": 0,
            "slots_ready": 0,
            "slots_empty": 0,
        }
        for record in records:
            counts["slots_total"] += 1
            if record.state == SlotState.ACTIVE:
                counts["slots_active"] += 1
            elif record.state == SlotState.DEGRADED:
                counts["slots_degraded"] += 1
            elif record.state == SlotState.BROKEN:
                counts["slots_broken"] += 1
            elif record.state == SlotState.READY:
                counts["slots_ready"] += 1
            elif record.state == SlotState.EMPTY:
                counts["slots_empty"] += 1
        return counts
