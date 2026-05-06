from __future__ import annotations

import collections
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runner.schemas.commands import RiskPolicy


@dataclass(slots=True)
class GuardDecision:
    allowed: bool
    reason: str = ""


class LocalRiskGuard:
    def __init__(self, policy: RiskPolicy, *, idempotency_path: str | Path | None = None) -> None:
        self._policy = policy
        self._order_ts: collections.deque[float] = collections.deque()
        self._modify_ts: collections.deque[float] = collections.deque()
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
            return
        if not isinstance(payload, dict):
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
            return GuardDecision(False, "basket_limit_exceeded")
        if len(self._order_ts) >= self._policy.max_order_per_minute:
            return GuardDecision(False, "order_rate_limit_exceeded")
        self._order_ts.append(now)
        return GuardDecision(True)

    def validate_modify_intent(self) -> GuardDecision:
        now = time.time()
        self._trim(self._modify_ts, now)
        if len(self._modify_ts) >= self._policy.max_modify_per_minute:
            return GuardDecision(False, "modify_rate_limit_exceeded")
        self._modify_ts.append(now)
        return GuardDecision(True)

    def _check_idempotency(self, key: str) -> GuardDecision:
        now = time.time()
        with self._lock:
            self._load_idempotency()
            self._trim_idempotency(now)
            key = str(key or "").strip()
            if not key:
                return GuardDecision(False, "missing_idempotency_key")
            if key in self._seen_idempotency:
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
        if upper in {"PLACE_ORDER", "MODIFY_ORDER", "CLOSE_ORDER"}:
            idempotency = self._check_idempotency(key)
            if not idempotency.allowed:
                return idempotency
        if upper == "PLACE_ORDER":
            decision = self.validate_order_intent(basket_count)
            if decision.allowed:
                self._mark_idempotency(key)
            return decision
        if upper == "MODIFY_ORDER":
            decision = self.validate_modify_intent()
            if decision.allowed:
                self._mark_idempotency(key)
            return decision
        if upper == "CLOSE_ORDER":
            self._mark_idempotency(key)
        return GuardDecision(True)
