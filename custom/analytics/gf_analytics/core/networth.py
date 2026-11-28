"""Net worth over time = investments (from the valuation engine) + balance-only accounts.

Balance-only accounts are Ghostfolio accounts that have balance history but no activities
(bank cash, CPF, 401k, ...). Accounts that hold activities are valued by the engine instead,
so their (cash) balance entries are ignored here to avoid double counting.

A balance applies from its date until the next entry (carried forward); before the first
entry the account counts as 0. Foreign balances are converted at each day's FX rate.
Net worth has no return figure on purpose: its change mixes savings with investment gains,
so the change is split into those two parts instead.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Callable, Optional

FxFn = Callable[[str, str, dt.date], float]
CATEGORIES = ("investments", "cash", "retirement")
DEFAULT_RETIREMENT_PATTERN = r"(?i)\b(cpf|psea|401k|403b|ira|srs|pension|retirement)\b"


@dataclass
class BalanceAccount:
    id: str
    name: str
    currency: str
    category: str  # "cash" | "retirement"


@dataclass
class BalanceEntry:
    account_id: str
    date: dt.date
    value: float


def classify(name: str, pattern: str = DEFAULT_RETIREMENT_PATTERN) -> str:
    return "retirement" if re.search(pattern, name or "") else "cash"


def _days(start: dt.date, end: dt.date) -> list[dt.date]:
    return [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]


def net_worth(investments: dict[dt.date, float], flows: dict[dt.date, float],
              accounts: list[BalanceAccount], entries: list[BalanceEntry], fx: FxFn,
              reporting_currency: str, start: dt.date, end: dt.date, stale_days: int = 45) -> dict:
    """investments: daily value of the investment portfolio (reporting currency);
    flows: external deposits(+)/withdrawals(-) into the investment accounts (reporting currency)."""
    days = _days(start, end)
    by_acct: dict[str, list[BalanceEntry]] = {}
    for e in sorted(entries, key=lambda e: e.date):
        by_acct.setdefault(e.account_id, []).append(e)

    series = {c: [0.0] * len(days) for c in CATEGORIES}
    rows, warnings = [], []
    for acc in accounts:
        hist = by_acct.get(acc.id, [])
        if not hist:
            continue
        i, current = 0, None
        for k, day in enumerate(days):
            while i < len(hist) and hist[i].date <= day:
                current = hist[i].value
                i += 1
            if current is None:  # entries before `start` still count: catch up once
                continue
            series[acc.category][k] += current * (1.0 if acc.currency == reporting_currency
                                                  else fx(acc.currency, reporting_currency, day))
        last = max((e for e in hist if e.date <= end), key=lambda e: e.date, default=None)
        if last is None:
            continue
        native = last.value
        rows.append({"id": acc.id, "name": acc.name, "currency": acc.currency, "category": acc.category,
                     "balance": native, "as_of": last.date.isoformat(),
                     "value": native * (1.0 if acc.currency == reporting_currency
                                        else fx(acc.currency, reporting_currency, end))})
        if (end - last.date).days > stale_days and native:
            warnings.append(f"{acc.name}: latest balance is from {last.date.isoformat()} "
                            f"({(end - last.date).days} days old); it is carried forward.")

    inv_dates = sorted(investments)
    j, last_inv = 0, 0.0
    for k, day in enumerate(days):
        while j < len(inv_dates) and inv_dates[j] <= day:
            last_inv = investments[inv_dates[j]]
            j += 1
        series["investments"][k] = last_inv
    total = [sum(series[c][k] for c in CATEGORIES) for k in range(len(days))]

    def at(cat, k):
        return series[cat][k] if cat != "total" else total[k]

    inv_flows = sum(v for d, v in flows.items() if start < d <= end)
    inv_gain = series["investments"][-1] - series["investments"][0] - inv_flows
    change = total[-1] - total[0]
    summary = {
        "start": start.isoformat(), "end": end.isoformat(),
        "total_start": total[0], "total_end": total[-1], "change": change,
        "investment_gain": inv_gain,                 # market return on the investment accounts
        "savings_and_other": change - inv_gain,      # everything else: saving, spending, CPF, ...
        "by_category_end": {c: at(c, -1) for c in CATEGORIES},
        "by_category_start": {c: at(c, 0) for c in CATEGORIES},
    }
    rows.sort(key=lambda r: (CATEGORIES.index(r["category"]), -r["value"]))
    return {"dates": [d.isoformat() for d in days], "series": series, "total": total,
            "summary": summary, "accounts": rows, "warnings": warnings}
