from __future__ import annotations

import collections
import queue
import threading
from dataclasses import dataclass
from typing import Callable

from runner.schemas.commands import RunnerCommand


@dataclass(slots=True)
class QueuedCommand:
    command: RunnerCommand
    completion: object | None = None


@dataclass(slots=True)
class CommandLease:
    command: RunnerCommand
    completion: object | None
    _ack: Callable[[], None]

    def ack(self) -> None:
        self._ack()


class AccountCommandQueue:
    """Serialize command handling per account while allowing parallelism across accounts."""

    def __init__(self) -> None:
        self._queues: dict[str, collections.deque[QueuedCommand]] = {}
        self._ready_accounts: queue.Queue[str] = queue.Queue()
        self._ready_set: set[str] = set()
        self._inflight: set[str] = set()
        self._lock = threading.Lock()

    def put(self, command: RunnerCommand, *, completion: object | None = None) -> None:
        account_key = command.account_queue_key()
        if not account_key:
            raise ValueError("command.account_id is required for queue routing")
        with self._lock:
            bucket = self._queues.setdefault(account_key, collections.deque())
            queued = QueuedCommand(command=command, completion=completion)
            if _is_sync_state_command(command):
                bucket.append(queued)
            else:
                # State refreshes are telemetry. They must not sit in front of
                # trade/lifecycle work for the same account, while FIFO among
                # non-SYNC commands is preserved.
                inserted = False
                for idx, item in enumerate(bucket):
                    if _is_sync_state_command(item.command):
                        bucket.insert(idx, queued)
                        inserted = True
                        break
                if not inserted:
                    bucket.append(queued)
            if account_key not in self._inflight and account_key not in self._ready_set:
                self._ready_set.add(account_key)
                self._ready_accounts.put(account_key)

    def get(self, timeout: float | None = None) -> CommandLease:
        account_key = self._ready_accounts.get(timeout=timeout)
        with self._lock:
            self._ready_set.discard(account_key)
            bucket = self._queues.get(account_key)
            if not bucket:
                raise queue.Empty()
            queued = bucket.popleft()
            self._inflight.add(account_key)

        def _ack() -> None:
            with self._lock:
                self._inflight.discard(account_key)
                bucket_inner = self._queues.get(account_key)
                if bucket_inner:
                    if bucket_inner and account_key not in self._ready_set:
                        self._ready_set.add(account_key)
                        self._ready_accounts.put(account_key)
                else:
                    self._queues.pop(account_key, None)

        return CommandLease(command=queued.command, completion=queued.completion, _ack=_ack)


def _is_sync_state_command(command: RunnerCommand) -> bool:
    command_type = getattr(command, "command_type", "")
    value = getattr(command_type, "value", command_type)
    return str(value or "").strip().upper() == "SYNC_STATE"
