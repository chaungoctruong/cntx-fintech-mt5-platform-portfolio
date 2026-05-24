from __future__ import annotations

import collections
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runner.schemas.commands import RiskPolicy


_log = logging.getLogger("runner.risk_guard.local")


_EXECUTION_IDEMPOTENT_COMMANDS = {
    "PLACE_ORDER",
    "CLOSE_ORDER",
    "CANCEL_ORDER",
    "CANCEL_ALL_PENDING_BY_MAGIC",
    "CANCEL_PENDING_BY_SYMBOL_ACCOUNT",
}

_EXECUTION_CANCEL_COMMANDS = {
    "CLOSE_ORDER",
    "CANCEL_ORDER",
    "CANCEL_ALL_PENDING_BY_MAGIC",
    "CANCEL_PENDING_BY_SYMBOL_ACCOUNT",
}


@dataclass(slots=True)
class GuardDecision:
    allowed: bool
    reason: str = ""


class LocalRiskGuard:
    def __init__(self, policy: RiskPolicy, *, idempotency_path: str | Path | None = None) -> None:
        self._policy = policy
        self._order_ts: collections.deque[float] = collections.deque()
        self._seen_idempotency: collections.OrderedDict[str, float] = collections.OrderedDict()
        self._idempotency_path = Path(idempotency_path).resolve() if idempotency_path else None
        self._lock = threading.RLock()
        self._load_idempotency()

    def _trim(self, bucket: collections.deque[float], now: float) -> None:
        while bucket and (now - bucket[0]) > 60.0:
            bucket.popleft()

    def _load_idempotency(self) -> None:
        path = self._idempotency_path
        if path is None or not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            _log.warning(
                "idempotency store unreadable; treating as empty",
                exc_info=True,
                extra={
                    "phase": "risk_guard_load_idempotency",
                    "reason": "store_json_invalid",
                    "path": str(path),
                    "hint": "previous duplicate-protection state lost; ALL retried commands within last hour may be re-executed",
                },
            )
            return
        if not isinstance(payload, dict):
            _log.warning(
                "idempotency store payload is not a dict",
                extra={
                    "phase": "risk_guard_load_idempotency",
                    "reason": "store_not_dict",
                    "path": str(path),
                    "content_type": type(payload).__name__,
                },
            )
            return
        raw_items = payload.get("keys")
        if not isinstance(raw_items, dict):
            raw_items = payload
        items = dict(raw_items)
        now = time.time()
        loaded: collections.OrderedDict[str, float] = collections.OrderedDict()
        for key, ts in sorted(items.items(), key=lambda item: float(item[1] or 0.0)):
            clean_key = str(key or "").strip()
            if not clean_key:
                continue
            try:
                observed_at = float(ts or 0.0)
            except Exception:
                observed_at = 0.0
            if observed_at > 0.0 and now - observed_at <= 3600.0:
                loaded[clean_key] = observed_at
        self._seen_idempotency = loaded

    def _persist_idempotency(self) -> None:
        path = self._idempotency_path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"updated_at": time.time(), "keys": dict(self._seen_idempotency)}
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        tmp.replace(path)

    def validate_order_intent(self, basket_count: int) -> GuardDecision:
        now = time.time()
        self._trim(self._order_ts, now)
        if basket_count >= self._policy.max_basket:
            _log.warning(
                "risk_guard: PLACE_ORDER rejected — basket limit exceeded",
                extra={
                    "phase": "risk_guard_validate_order",
                    "reason": "basket_limit_exceeded",
                    "basket_count": basket_count,
                    "max_basket": self._policy.max_basket,
                    "hint": "bot has already opened max_basket positions; close some before opening more or raise the policy",
                },
            )
            return GuardDecision(False, "basket_limit_exceeded")
        if len(self._order_ts) >= self._policy.max_order_per_minute:
            _log.warning(
                "risk_guard: PLACE_ORDER rejected — order rate limit",
                extra={
                    "phase": "risk_guard_validate_order",
                    "reason": "order_rate_limit_exceeded",
                    "orders_last_60s": len(self._order_ts),
                    "max_order_per_minute": self._policy.max_order_per_minute,
                    "hint": "bot is firing orders too fast; check strategy logic for runaway loop",
                },
            )
            return GuardDecision(False, "order_rate_limit_exceeded")
        self._order_ts.append(now)
        return GuardDecision(True)

    def _check_idempotency(self, key: str) -> GuardDecision:
        now = time.time()
        with self._lock:
            self._load_idempotency()
            self._trim_idempotency(now)
            key = str(key or "").strip()
            if not key:
                _log.warning(
                    "risk_guard: order rejected — missing idempotency key",
                    extra={
                        "phase": "risk_guard_idempotency",
                        "reason": "missing_idempotency_key",
                    "hint": "execution commands must include idempotency_key; check command_channel translation",
                    },
                )
                return GuardDecision(False, "missing_idempotency_key")
            if key in self._seen_idempotency:
                _log.info(
                    "risk_guard: order rejected — duplicate within idempotency window",
                    extra={
                        "phase": "risk_guard_idempotency",
                        "reason": "duplicate_idempotency_key",
                        "idempotency_key": key,
                        "first_seen_at": self._seen_idempotency[key],
                        "first_seen_age_sec": round(now - self._seen_idempotency[key], 3),
                        "hint": "intentional protection against replay; investigate if a legitimate retry is being blocked",
                    },
                )
                return GuardDecision(False, "duplicate_idempotency_key")
            return GuardDecision(True)

    def _trim_idempotency(self, now: float) -> None:
        while self._seen_idempotency:
            _, ts = next(iter(self._seen_idempotency.items()))
            if now - ts <= 3600.0:
                break
            self._seen_idempotency.popitem(last=False)

    def _mark_idempotency(self, key: str) -> None:
        key = str(key or "").strip()
        if key:
            with self._lock:
                self._load_idempotency()
                self._seen_idempotency[key] = time.time()
                self._trim_idempotency(time.time())
                self._persist_idempotency()

    def validate_command(self, command_type: str, *, basket_count: int = 0, idempotency_key: str = "") -> GuardDecision:
        upper = str(command_type or "").upper()
        key = str(idempotency_key or "").strip()
        if upper in _EXECUTION_IDEMPOTENT_COMMANDS:
            idempotency = self._check_idempotency(key)
            if not idempotency.allowed:
                return idempotency
        if upper == "PLACE_ORDER":
            decision = self.validate_order_intent(basket_count)
            if decision.allowed:
                self._mark_idempotency(key)
            return decision
        if upper in _EXECUTION_CANCEL_COMMANDS:
            self._mark_idempotency(key)
        return GuardDecision(True)
