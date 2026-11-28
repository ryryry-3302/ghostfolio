"""Money-weighted return (XIRR).

Sign convention (investor's perspective): money paid into the portfolio is negative,
money taken out (and the ending value) is positive. Day count is Actual/365, matching
spreadsheet XIRR.
"""

from __future__ import annotations

import datetime as dt
from typing import Iterable, Optional

Flow = tuple[dt.date, float]


def _npv(rate: float, flows: list[Flow], t0: dt.date) -> float:
    return sum(a / (1.0 + rate) ** ((d - t0).days / 365.0) for d, a in flows)


def xirr(flows: Iterable[Flow], *, tol: float = 1e-10, max_iter: int = 300) -> Optional[float]:
    """Annualized internal rate of return for irregularly dated cash flows.

    Returns None when the rate is undefined: no flows, all flows of one sign, or no root
    found in (-99.99%, +1e11%). Same-day flows are summed first.
    """
    merged: dict[dt.date, float] = {}
    for d, a in flows:
        merged[d] = merged.get(d, 0.0) + float(a)
    fl = sorted((d, a) for d, a in merged.items() if abs(a) > 1e-12)
    if not fl or not any(a > 0 for _, a in fl) or not any(a < 0 for _, a in fl):
        return None
    t0 = fl[0][0]
    if all(d == t0 for d, _ in fl):
        return None

    # Bracket a sign change. NPV is monotonic in rate for conventional flow patterns but not
    # always, so scan a grid and take the bracket closest to 0%.
    grid = [-0.9999, -0.99, -0.95, -0.9, -0.75, -0.5, -0.25, -0.1, 0.0, 0.1, 0.25, 0.5, 1.0,
            2.0, 5.0, 10.0, 100.0, 1000.0, 1e4, 1e6, 1e9]  # very short periods annualize extremely
    values = [(r, _npv(r, fl, t0)) for r in grid]
    brackets = [(a, b) for (a, fa), (b, fb) in zip(values, values[1:]) if fa == 0 or fa * fb < 0]
    if not brackets:
        return None
    lo, hi = min(brackets, key=lambda br: min(abs(br[0]), abs(br[1])))
    f_lo = _npv(lo, fl, t0)
    if f_lo == 0:
        return lo
    # Bisection: slower than Newton but cannot diverge.
    for _ in range(max_iter):
        mid = (lo + hi) / 2.0
        f_mid = _npv(mid, fl, t0)
        if abs(f_mid) < tol or (hi - lo) / 2.0 < tol:
            return mid
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2.0


def period_return_from_annual(annual: Optional[float], days: int) -> Optional[float]:
    """De-annualize: the money-weighted return earned over a period of `days`."""
    if annual is None or days <= 0:
        return None
    return (1.0 + annual) ** (days / 365.0) - 1.0
