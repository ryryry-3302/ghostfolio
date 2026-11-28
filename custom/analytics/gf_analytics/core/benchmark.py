"""Benchmark engine.

A. Time-weighted comparison: total-return index of the benchmark built from split-adjusted
   closes plus dividends net of withholding tax:  r_t = (P_t + D_t * (1 - wht)) / P_{t-1} - 1,
   D_t = gross dividend per share with ex-date t.
B. Cash-flow-matched simulation: every external flow of the real portfolio (same dates, same
   amounts) is invested in the benchmark instead. The result is a Valuation, so XIRR/TWR are
   computed by exactly the same code as for the real portfolio.

Avoiding double counting: dividends are added explicitly, so the provider's dividend-adjusted
close is never used here (it is only used to cross-check the index when wht = 0).

Simulation rules
- A flow on day d is converted to the trading currency at d's FX rate and executed at the first
  close on or after d (weekend/holiday deposits buy on the next trading day). Until then it sits
  as cash, exactly like a real deposit.
- Fees: fee_fixed (trading currency) + fee_pct of the order, per buy/sell; none when fee_fixed and
  fee_pct are 0. Whole-share mode keeps the remainder as cash, invested with the next order.
- Dividends: units held before the ex-date x gross x (1 - wht). Policy 'reinvest' with fractional
  shares reinvests at the ex-date close without fees (pay dates are not available; the few weeks'
  difference is ignored). Otherwise (policy 'cash', or whole shares) dividends accumulate as cash
  and are swept, with any whole-share remainder, into the next contribution's order.
- Withdrawals sell units at the execution close (plus fees) and pay out the amount.
"""

from __future__ import annotations

import bisect
import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Optional

from .valuation import DayValue, ExternalFlow, FxFn, Valuation, flow_sign


@dataclass
class MarketSeries:
    currency: str
    closes: list[tuple[dt.date, float]]                 # split-adjusted, ascending
    dividends: dict[dt.date, float] = field(default_factory=dict)  # ex-date -> gross per share

    def __post_init__(self):
        self.closes = sorted(self.closes)
        self._dates = [d for d, _ in self.closes]
        self._px = [p for _, p in self.closes]

    def close_on_or_before(self, day: dt.date) -> Optional[float]:
        i = bisect.bisect_right(self._dates, day) - 1
        return self._px[i] if i >= 0 else None

    def next_trading_day(self, day: dt.date) -> Optional[dt.date]:
        i = bisect.bisect_left(self._dates, day)
        return self._dates[i] if i < len(self._dates) else None

    def close_on(self, day: dt.date) -> Optional[float]:
        i = bisect.bisect_left(self._dates, day)
        return self._px[i] if i < len(self._dates) and self._dates[i] == day else None


@dataclass
class SimulationConfig:
    withholding_tax: float = 0.0
    fee_fixed: float = 0.0
    fee_pct: float = 0.0
    fractional: bool = True
    dividend_policy: str = "reinvest"      # 'reinvest' | 'cash'


def total_return_returns(series: MarketSeries, withholding_tax: float) -> dict[dt.date, float]:
    """Daily total returns on trading days (dividends net of withholding tax)."""
    out: dict[dt.date, float] = {}
    prev: Optional[float] = None
    for d, p in series.closes:
        if prev is not None:
            div = series.dividends.get(d, 0.0) * (1.0 - withholding_tax)
            out[d] = (p + div) / prev - 1.0
        prev = p
    # dividends whose ex-date is not a trading day in the series are attached to the next one
    for d, amt in series.dividends.items():
        if series.close_on(d) is None:
            nd = series.next_trading_day(d)
            if nd in out:
                i = series._dates.index(nd)
                out[nd] = (series._px[i] + amt * (1 - withholding_tax)) / series._px[i - 1] - 1.0
    return out


def total_return_returns_reporting(series: MarketSeries, withholding_tax: float, fx: FxFn,
                                   reporting_currency: str, start: dt.date, end: dt.date) -> dict[dt.date, float]:
    """Daily (calendar-day) total returns in the reporting currency, for method A.

    One unit is held from `start`; net dividends are reinvested at the ex-date close (a dividend
    whose ex-date is not a trading day is reinvested at the next close). Each day's value is
    units x last close x FX, so currency moves count exactly as they do for the real portfolio
    and for the simulation (with which it coincides when fees are zero and shares fractional)."""
    out: dict[dt.date, float] = {}
    units, pending, prev = 1.0, 0.0, None
    day = start
    while day <= end:
        pending += series.dividends.get(day, 0.0)
        px_today = series.close_on(day)
        if px_today is not None and pending:
            units *= 1.0 + pending * (1.0 - withholding_tax) / px_today
            pending = 0.0
        px = series.close_on_or_before(day)
        if px is not None:
            v = units * px * fx(series.currency, reporting_currency, day)
            if prev is not None and prev > 0:
                out[day] = v / prev - 1.0
            prev = v
        day += dt.timedelta(days=1)
    return out


def _order_fee(cfg: SimulationConfig, notional: float) -> float:
    if notional <= 0:
        return 0.0
    return cfg.fee_fixed + cfg.fee_pct * notional


def simulate(flows: list[ExternalFlow], series: MarketSeries, cfg: SimulationConfig, fx: FxFn,
             reporting_currency: str, end: dt.date) -> Valuation:
    """Invest each external flow in the benchmark; value daily in the reporting currency."""
    warnings: list[str] = []
    fls = sorted([f for f in flows if f.kind in ("DEPOSIT", "WITHDRAWAL")], key=lambda f: f.date)
    if not fls:
        return Valuation([], {}, ["no external flows to simulate"])
    if not series.closes:
        return Valuation([], {}, ["no market data for benchmark"])
    ccy = series.currency
    start = fls[0].date
    if series.closes[0][0] > start:
        warnings.append(f"benchmark prices start {series.closes[0][0]}, after the first flow {start}; "
                        "earlier flows wait in cash until then")

    flows_by_day: dict[dt.date, list[ExternalFlow]] = {}
    for f in fls:
        flows_by_day.setdefault(f.date, []).append(f)

    units = 0.0
    cash = 0.0              # trading currency, uninvested
    pending_buy = 0.0       # trading currency waiting for the next close (contributions)
    pending_sell = 0.0      # trading currency to raise at the next close (withdrawals)
    fees_paid = 0.0
    dividends_net = 0.0
    days: list[DayValue] = []
    day = start
    while day <= end:
        flow_rep = 0.0
        for f in flows_by_day.get(day, []):
            sign = flow_sign(f.kind)
            amt_ccy = f.amount * fx(f.currency, ccy, day)
            flow_rep += sign * f.amount * fx(f.currency, reporting_currency, day)
            if sign > 0:
                cash += amt_ccy
                pending_buy += amt_ccy
            else:
                pending_sell += amt_ccy

        px = series.close_on(day)
        if px is not None:
            # dividends on ex-date: units held before today's orders
            gross = series.dividends.get(day, 0.0)
            if gross and units > 0:
                net = units * gross * (1.0 - cfg.withholding_tax)
                dividends_net += net
                if cfg.dividend_policy == "reinvest" and cfg.fractional:
                    units += net / px          # reinvested at the ex-date close, no fee
                else:
                    cash += net                # swept into the next contribution's order
            if pending_sell > 0:
                need = pending_sell + _order_fee(cfg, pending_sell)
                from_cash = min(cash, need)
                cash -= from_cash
                need -= from_cash
                sell_units = need / px
                if sell_units > units + 1e-9:
                    warnings.append(f"{day}: withdrawal exceeds simulated holdings")
                    sell_units = units
                units -= sell_units
                fees_paid += _order_fee(cfg, pending_sell)
                pending_sell = 0.0
                pending_buy = min(pending_buy, cash)
            if pending_buy > 0 and cash > 0:
                budget = cash  # all uninvested cash: the contribution plus any swept remainder
                fee = _order_fee(cfg, budget)
                investable = budget - fee
                if investable > 0:
                    buy_units = investable / px if cfg.fractional else math.floor(investable / px)
                    spent = buy_units * px + (fee if buy_units > 0 else 0.0)
                    units += buy_units
                    cash -= spent
                    fees_paid += fee if buy_units > 0 else 0.0
                pending_buy = 0.0

        mark = series.close_on_or_before(day)
        sec_value = units * mark * fx(ccy, reporting_currency, day) if mark else 0.0
        days.append(DayValue(day, sec_value, cash * fx(ccy, reporting_currency, day), flow_rep))
        day += dt.timedelta(days=1)

    v = Valuation(days, {"units": units}, warnings)
    v.positions.update({"fees_paid": fees_paid, "dividends_net": dividends_net, "cash": cash})
    return v


def opening_flow(value: float, day: dt.date, currency: str) -> list[ExternalFlow]:
    """For a sub-period comparison: the benchmark starts with the real portfolio's value."""
    return [ExternalFlow(day, value, currency, "DEPOSIT")] if value > 0 else []
