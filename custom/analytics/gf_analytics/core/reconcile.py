"""Anchor reconstructed broker cash to actual broker cash balances.

The valuation engine reconstructs cash (deposits - buys - fees + sells + dividends). Small things
that are not in the records (broker FX spreads, unrecorded fees, estimated dividends) make that
estimate drift. When the user records the actual cash held at the brokers, the actual figure wins:
from each observation date, cash = reconstructed + (actual - reconstructed on that date), until the
next observation. Days before the first observation are unchanged, so the whole drift shows up on
the first observation date (a one-off step in the time-weighted return, never spread backwards).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

from .valuation import Valuation


def anchor_cash(v: Valuation, actual: dict[dt.date, float]) -> tuple[Valuation, list[dict]]:
    """actual: observation date -> actual total broker cash in the reporting currency.
    Returns the adjusted valuation and one record per observation used."""
    if not actual or not v.days:
        return v, []
    first, last = v.days[0].date, v.days[-1].date
    obs = sorted((d, a) for d, a in actual.items() if first <= d <= last)
    if not obs:
        return v, []
    recon = {d.date: d.cash for d in v.days}
    records, offsets = [], []
    for d, a in obs:
        off = a - recon[d]
        offsets.append((d, off))
        records.append({"date": d.isoformat(), "reconstructed": recon[d], "actual": a, "difference": off})
    days, i, off = [], -1, 0.0
    for day in v.days:
        while i + 1 < len(offsets) and offsets[i + 1][0] <= day.date:
            i += 1
            off = offsets[i][1]
        days.append(replace(day, cash=day.cash + off) if i >= 0 else day)
    return Valuation(days=days, positions=v.positions, warnings=list(v.warnings)), records
