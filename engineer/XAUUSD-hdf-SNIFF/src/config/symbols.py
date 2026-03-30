from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SymbolSpec:
    base: str
    mapped: str = "" 

    def with_mapped(self, mapped: str) -> "SymbolSpec":
        return SymbolSpec(base=self.base, mapped=mapped)


def normalize_symbol_base(s: str, default: str = "XAUUSD") -> str:
    v = (s or "").strip().upper()
    return v if v else default
