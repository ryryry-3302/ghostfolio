"""Performance report for an arbitrary period: XIRR (money-weighted) and TWR (time-weighted)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Optional

from .twr import annualize, chain, daily_returns, index_series
from .valuation import Valuation
from .xirr import period_return_from_annual, xirr


@dataclass
class PeriodMetrics:
    start: dt.date
    end: dt.date
    days: int
    value_start: float
    value_end: float
    deposits: float
    withdrawals: float
    net_flows: float
    gain: float
    xirr: Optional[float]
    mwr_period_return: Optional[float]
    twr_cumulative: Optional[float]
    twr_annualized: Optional[float]

    def as_dict(self) -> dict:
        d = self.__dict__.copy()
        d["start"], d["end"] = self.start.isoformat(), self.end.isoformat()
        return d


def period_metrics(valuation: Valuation, start: dt.date, end: dt.date,
                   returns: Optional[dict[dt.date, float]] = None) -> Optional[PeriodMetrics]:
    """Metrics over [start, end]. The value at the close of `start` is treated as the opening
    investment; flows strictly after `start` up to and including `end` are external flows.
    If `start` precedes the first valuation day, the period starts from inception (value 0)."""
    values = valuation.values()
    if not values:
        return None
    first = min(values)
    if end < first:
        return None
    end = min(end, max(values))
    inception = start < first
    v_start = 0.0 if inception else values.get(start, 0.0)
    v_end = values[end]
    flows = valuation.flows()
    lo = (first - dt.timedelta(days=1)) if inception else start
    in_period = {d: f for d, f in flows.items() if lo < d <= end}

    xirr_flows = [(lo if inception else start, -v_start)] if v_start else []
    xirr_flows += [(d, -f) for d, f in in_period.items()]
    xirr_flows.append((end, v_end))
    rate = xirr(xirr_flows)

    if returns is None:
        returns = daily_returns(values, flows).returns
    twr = chain(returns, lo, end)
    days = (end - (first if inception else start)).days
    dep = sum(f for f in in_period.values() if f > 0)
    wd = -sum(f for f in in_period.values() if f < 0)
    return PeriodMetrics(
        start=first if inception else start, end=end, days=days, value_start=v_start, value_end=v_end,
        deposits=dep, withdrawals=wd, net_flows=dep - wd, gain=v_end - v_start - (dep - wd),
        xirr=rate, mwr_period_return=period_return_from_annual(rate, days),
        twr_cumulative=twr, twr_annualized=annualize(twr, days))


def calendar_breakdown(valuation: Valuation, returns: dict[dt.date, float],
                       start: dt.date, end: dt.date) -> tuple[list[dict], list[dict]]:
    """Per calendar year and month within [start, end]: TWR, plus XIRR/flows per year."""
    values = valuation.values()
    if not values:
        return [], []
    first = max(min(values), start)
    end = min(end, max(values))
    years, months = [], []
    for y in range(first.year, end.year + 1):
        ys = max(dt.date(y - 1, 12, 31), first - dt.timedelta(days=1))
        ye = min(dt.date(y, 12, 31), end)
        m = period_metrics(valuation, ys, ye, returns)
        if m:
            row = m.as_dict()
            row["year"] = y
            row["partial"] = ys != dt.date(y - 1, 12, 31) or ye != dt.date(y, 12, 31)
            years.append(row)
        for mo in range(1, 13):
            ms = dt.date(y, mo, 1) - dt.timedelta(days=1)
            me = (dt.date(y + (mo == 12), mo % 12 + 1, 1) - dt.timedelta(days=1))
            if me < first or ms >= end:
                continue
            r = chain(returns, max(ms, first - dt.timedelta(days=1)), min(me, end))
            months.append({"month": f"{y}-{mo:02d}", "twr": r,
                           "partial": ms < first - dt.timedelta(days=1) or me > end})
    return years, months


def report(valuation: Valuation, start: dt.date, end: dt.date) -> dict:
    values = valuation.values()
    dr = daily_returns(values, valuation.flows())
    summary = period_metrics(valuation, start, end, dr.returns)
    years, months = calendar_breakdown(valuation, dr.returns, start, end)
    if summary is None:
        return {"summary": None, "yearly": [], "monthly": [], "series": [], "warnings": valuation.warnings}
    s_from = summary.start if summary.value_start == 0 else summary.start
    days = [d for d in valuation.days if s_from <= d.date <= summary.end]
    dates = [d.date for d in days]
    idx = index_series({d: r for d, r in dr.returns.items() if d > s_from}, dates)
    net_invested, series = summary.value_start, []
    for d, level in zip(days, idx):
        if d.date > s_from:
            net_invested += d.flow
        series.append({"date": d.date.isoformat(), "value": round(d.total, 2),
                       "securities": round(d.securities, 2), "cash": round(d.cash, 2),
                       "net_invested": round(net_invested, 2), "twr_index": round(level, 4)})
    warnings = list(valuation.warnings)
    if dr.undefined_days:
        warnings.append(f"time-weighted return undefined on {len(dr.undefined_days)} days "
                        f"(non-positive starting value), first {dr.undefined_days[0]}")
    if summary.twr_annualized is None and summary.twr_cumulative is not None:
        warnings.append("period shorter than one year: returns are not annualized")
    return {"summary": summary.as_dict(), "yearly": years, "monthly": months,
            "series": series, "warnings": warnings}
