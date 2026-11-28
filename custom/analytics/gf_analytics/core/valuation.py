"""Daily portfolio valuation from activities, splits, prices, FX and external cash flows.

Model
- Positions are kept in *current* share terms: an activity before a split date is scaled by
  the split ratio (Ghostfolio's rule: activities strictly before the split date are adjusted),
  consistent with split-adjusted provider prices.
- Securities are valued at the last close on or before each day (carried forward over
  weekends/holidays). If no price exists yet, the last traded price is used and flagged.
- Cash is reconstructed in the reporting currency: deposits add, buys/fees subtract,
  sells/dividends/interest add, each converted at that day's FX rate. This assumes currency
  conversion happens at the transaction date's reference rate and ignores FX moves on idle
  foreign cash (a documented approximation; broker statements would make it exact).
- External flows: DEPOSIT (+) / WITHDRAWAL (-). TRANSFER_IN/OUT count only for account-level
  views; at the consolidated level they cancel and are ignored.
"""

from __future__ import annotations

import bisect
import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, Optional

CASH_IN_TYPES = {"SELL", "DIVIDEND", "INTEREST"}


@dataclass(frozen=True)
class Activity:
    date: dt.date
    seq: float              # intraday ordering (e.g. timestamp seconds)
    type: str               # BUY SELL DIVIDEND FEE INTEREST LIABILITY
    symbol: str             # "<dataSource>:<symbol>"
    currency: str
    quantity: float
    unit_price: float
    fee: float
    account_id: Optional[str] = None


@dataclass(frozen=True)
class ExternalFlow:
    date: dt.date
    amount: float           # positive number; direction comes from kind
    currency: str
    kind: str               # DEPOSIT WITHDRAWAL TRANSFER_IN TRANSFER_OUT
    account_id: Optional[str] = None
    date_is_estimated: bool = False


@dataclass(frozen=True)
class Split:
    date: dt.date
    numerator: int
    denominator: int


@dataclass
class DayValue:
    date: dt.date
    securities: float
    cash: float
    flow: float             # net external flow on this day, reporting currency (+ in, - out)

    @property
    def total(self) -> float:
        return self.securities + self.cash


@dataclass
class Valuation:
    days: list[DayValue]
    positions: dict[str, float]
    warnings: list[str] = field(default_factory=list)

    def values(self) -> dict[dt.date, float]:
        return {d.date: d.total for d in self.days}

    def flows(self) -> dict[dt.date, float]:
        return {d.date: d.flow for d in self.days if d.flow}


class PriceBook:
    """Last-close-on-or-before lookup per symbol."""

    def __init__(self, prices: dict[str, list[tuple[dt.date, float]]]):
        self._dates = {s: [d for d, _ in sorted(v)] for s, v in prices.items()}
        self._vals = {s: [p for _, p in sorted(v)] for s, v in prices.items()}

    def on_or_before(self, symbol: str, day: dt.date) -> Optional[float]:
        ds = self._dates.get(symbol)
        if not ds:
            return None
        i = bisect.bisect_right(ds, day) - 1
        return self._vals[symbol][i] if i >= 0 else None


FxFn = Callable[[str, str, dt.date], float]


def split_factor(splits: list[Split], activity_date: dt.date) -> float:
    f = 1.0
    for s in splits:
        if s.date > activity_date:
            f *= s.numerator / s.denominator
    return f


def flow_sign(kind: str) -> int:
    return {"DEPOSIT": 1, "TRANSFER_IN": 1, "WITHDRAWAL": -1, "TRANSFER_OUT": -1}[kind]


def value_portfolio(
    activities: list[Activity],
    flows: list[ExternalFlow],
    splits: dict[str, list[Split]],
    prices: PriceBook,
    fx: FxFn,
    reporting_currency: str,
    end: dt.date,
    *,
    account_id: Optional[str] = None,
    include_cash: bool = True,
) -> Valuation:
    warnings: list[str] = []
    acts = [a for a in activities if account_id is None or a.account_id == account_id]
    fls = []
    for f in flows:
        if account_id is None:
            if f.kind in ("TRANSFER_IN", "TRANSFER_OUT"):
                continue  # internal at the consolidated level
        elif f.account_id != account_id:
            continue
        fls.append(f)

    starts = [a.date for a in acts] + [f.date for f in fls]
    if not starts:
        return Valuation([], {}, ["no activities or cash flows"])
    start = min(starts)

    acts_by_day: dict[dt.date, list[Activity]] = defaultdict(list)
    for a in sorted(acts, key=lambda a: (a.date, a.seq)):
        acts_by_day[a.date].append(a)
    flows_by_day: dict[dt.date, list[ExternalFlow]] = defaultdict(list)
    for f in fls:
        flows_by_day[f.date].append(f)

    positions: dict[str, float] = defaultdict(float)
    currency_of: dict[str, str] = {}
    last_trade_price: dict[str, float] = {}
    fallback_warned: set[str] = set()
    cash = 0.0
    negative_cash_days = 0
    first_negative: Optional[dt.date] = None
    days: list[DayValue] = []

    day = start
    while day <= end:
        flow_today = 0.0
        for f in flows_by_day.get(day, []):
            amt = flow_sign(f.kind) * f.amount * fx(f.currency, reporting_currency, day)
            flow_today += amt
            cash += amt
        for a in acts_by_day.get(day, []):
            factor = split_factor(splits.get(a.symbol, []), a.date)
            qty = a.quantity * factor
            px = a.unit_price / factor if factor else a.unit_price
            rate = fx(a.currency, reporting_currency, day)
            currency_of[a.symbol] = a.currency
            if a.type == "BUY":
                positions[a.symbol] += qty
                cash -= (a.quantity * a.unit_price + a.fee) * rate
                if px > 0:
                    last_trade_price[a.symbol] = px
            elif a.type == "SELL":
                positions[a.symbol] -= qty
                if positions[a.symbol] < -1e-9:
                    warnings.append(f"{day}: position in {a.symbol} negative after sell")
                if abs(positions[a.symbol]) < 1e-9:
                    positions[a.symbol] = 0.0
                cash += (a.quantity * a.unit_price - a.fee) * rate
                if px > 0:
                    last_trade_price[a.symbol] = px
            elif a.type in ("DIVIDEND", "INTEREST"):
                cash += (a.quantity * a.unit_price - a.fee) * rate
            elif a.type == "FEE":
                cash -= (a.fee + a.quantity * a.unit_price) * rate
            else:
                warnings.append(f"{day}: activity type {a.type} for {a.symbol} ignored")

        sec_value = 0.0
        for sym, qty in positions.items():
            if abs(qty) < 1e-12:
                continue
            px = prices.on_or_before(sym, day)
            if px is None:
                px = last_trade_price.get(sym, 0.0)
                if sym not in fallback_warned:
                    fallback_warned.add(sym)
                    warnings.append(f"{sym}: no market price on or before {day}; using last traded price")
            sec_value += qty * px * fx(currency_of[sym], reporting_currency, day)

        if include_cash and cash < -0.01:
            negative_cash_days += 1
            first_negative = first_negative or day
        days.append(DayValue(day, sec_value, cash if include_cash else 0.0, flow_today))
        day += dt.timedelta(days=1)

    if negative_cash_days:
        warnings.append(
            f"reconstructed cash is negative on {negative_cash_days} days (first {first_negative}): "
            "purchases happened before the recorded deposit dates (deposit dates are estimates) "
            "or a deposit is missing")
    return Valuation(days, {k: v for k, v in positions.items() if abs(v) > 1e-9}, warnings)
