"""Resident slot worker supervisor skeleton.

The supervisor builds per-slot worker commands and can start them only when
explicitly requested. It does not contact Linux backend and does not place
orders.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(slots=True)
class ResidentWorkerPlan:
    slot_id: str
    terminal_path: str
    broker: str
    server: str
    command: list[str]
    started: bool = False
    pid: int = 0

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["command"] = [item if "PASSWORD" not in item.upper() else "***" for item in self.command]
        return data


class ResidentSlotSupervisor:
    def __init__(
        self,
        *,
        slots_root: str | Path,
        broker: str,
        server: str,
        python_exe: str | None = None,
    ) -> None:
        self.slots_root = Path(slots_root).resolve()
        self.broker = str(broker or "").strip()
        self.server = str(server or "").strip()
        self.python_exe = python_exe or sys.executable

    def build_plan(self, *, from_slot: int, to_slot: int, once: bool = False) -> list[ResidentWorkerPlan]:
        plans: list[ResidentWorkerPlan] = []
        for idx in range(max(1, int(from_slot)), max(int(from_slot), int(to_slot)) + 1):
            slot_id = f"slot_{idx:02d}"
            terminal_path = str((self.slots_root / slot_id / "terminal64.exe").resolve())
            command = [
                self.python_exe,
                "-m",
                "runner.app.worker.resident_slot_worker",
                "--slot-id",
                slot_id,
                "--terminal-path",
                terminal_path,
                "--broker",
                self.broker,
                "--server",
                self.server,
            ]
            if once:
                command.append("--once")
            plans.append(ResidentWorkerPlan(slot_id, terminal_path, self.broker, self.server, command))
        return plans

    def start(self, *, from_slot: int, to_slot: int, once: bool = False, execute: bool = False) -> list[ResidentWorkerPlan]:
        plans = self.build_plan(from_slot=from_slot, to_slot=to_slot, once=once)
        if not execute:
            return plans
        env = os.environ.copy()
        for plan in plans:
            proc = subprocess.Popen(
                plan.command,
                cwd=str(Path(__file__).resolve().parents[2]),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            plan.started = True
            plan.pid = int(proc.pid)
        return plans
