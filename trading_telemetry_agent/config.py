"""Configuration for the read-only telemetry agent."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AgentConfig:
    symbols: tuple[str, ...] = ()
    timeframe: str | None = None
    poll_interval_seconds: float = 1.0
    history_lookback_minutes: int = 60
    emit_heartbeat: bool = True
    emit_baseline: bool = False
    sink: str = "stdout"
    file_path: Path | None = None

    def __post_init__(self) -> None:
        if self.poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        if self.history_lookback_minutes <= 0:
            raise ValueError("history_lookback_minutes must be positive")
        if self.sink not in {"stdout", "file", "noop"}:
            raise ValueError("sink must be stdout, file, or noop")
        if self.sink == "file" and self.file_path is None:
            raise ValueError("file_path is required when sink='file'")
