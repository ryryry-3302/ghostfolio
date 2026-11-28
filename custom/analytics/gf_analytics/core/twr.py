"""Time-weighted return (TWR) from a daily valuation series and external flows.

Convention: external flows are assumed to arrive at the *start* of their day, so the
daily return is  r_t = V_t / (V_{t-1} + F_t) - 1. This also handles the very first
deposit (V_{t-1} = 0) without dividing by zero. Days whose base (V_{t-1} + F_t) is not
positive have no defined return; they are skipped and reported.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Optional

EPS = 1e-9


@dataclass
class DailyReturns:
    returns: dict[dt.date, float]
    undefined_days: list[dt.date] = field(default_factory=list)


def daily_returns(values: dict[dt.date, float], flows: dict[dt.date, float]) -> DailyReturns:
    out: dict[dt.date, float] = {}
    undefined: list[dt.date] = []
    prev = 0.0
    for d in sorted(values):
        base = prev + flows.get(d, 0.0)
        v = values[d]
        if base > EPS:
            out[d] = v / base - 1.0
        elif abs(base) <= EPS and abs(v) <= EPS:
            pass  # nothing invested yet: no return, nothing to flag
        else:
            undefined.append(d)
        prev = v
    return DailyReturns(out, undefined)


def chain(returns: dict[dt.date, float], start: Optional[dt.date] = None,
          end: Optional[dt.date] = None) -> Optional[float]:
    """Cumulative return of daily returns in (start, end]. None if no returns in range."""
    growth, n = 1.0, 0
    for d, r in returns.items():
        if (start is None or d > start) and (end is None or d <= end):
            growth *= 1.0 + r
            n += 1
    return growth - 1.0 if n else None


def annualize(cumulative: Optional[float], days: int, *, min_days: int = 365) -> Optional[float]:
    """Annualize a cumulative return. Periods shorter than `min_days` are not annualized
    (extrapolating a few weeks of returns to a year is misleading)."""
    if cumulative is None or days < min_days or cumulative <= -1.0:
        return None
    return (1.0 + cumulative) ** (365.0 / days) - 1.0


def index_series(returns: dict[dt.date, float], dates: list[dt.date], base: float = 100.0) -> list[float]:
    """Growth index (starts at `base`) aligned to `dates`; days without a return stay flat."""
    level, out = base, []
    for d in dates:
        r = returns.get(d)
        if r is not None:
            level *= 1.0 + r
        out.append(level)
    return out
