"""FX providers behind one interface: rate(from, to, day) using last observation on/before day.

- "ecb": European Central Bank reference rates via the Frankfurter API (base EUR), cached in
  analytics.fx_observation. Cross rates are triangulated through EUR.
- "ghostfolio": Ghostfolio's own Yahoo series (USD<CCY>), read from its MarketData table.
Switching provider never changes the analytics code, only the rates.
"""

from __future__ import annotations

import bisect
import datetime as dt
import json
import urllib.request
from typing import Optional

from .db import Database

FRANKFURTER = "https://api.frankfurter.dev/v1"
ECB_CURRENCIES = ("USD", "SGD", "GBP")


class FxError(RuntimeError):
    pass


class SeriesFx:
    """rate(a, b, day) from per-currency series quoted against a common base."""

    def __init__(self, base: str, series: dict[str, list[tuple[dt.date, float]]], name: str):
        self.base, self.name = base, name
        self._d = {c: [d for d, _ in v] for c, v in series.items()}
        self._v = {c: [r for _, r in v] for c, v in series.items()}
        self.missing: set[str] = set()

    def _per_base(self, ccy: str, day: dt.date) -> float:
        if ccy == self.base:
            return 1.0
        ds = self._d.get(ccy)
        if not ds:
            raise FxError(f"{self.name}: no FX series for {self.base}/{ccy}")
        i = bisect.bisect_right(ds, day) - 1
        if i < 0:
            self.missing.add(f"{self.base}/{ccy} before {ds[0]}")
            i = 0  # before the first observation: use the earliest (flagged)
        return self._v[ccy][i]

    def __call__(self, a: str, b: str, day: dt.date) -> float:
        if a == b:
            return 1.0
        return self._per_base(b, day) / self._per_base(a, day)

    def first_dates(self) -> dict[str, Optional[dt.date]]:
        return {c: (v[0] if v else None) for c, v in self._d.items()}


def fetch_frankfurter(start: dt.date, end: dt.date, currencies=ECB_CURRENCIES, timeout=30) -> list[tuple[str, dt.date, float]]:
    url = f"{FRANKFURTER}/{start.isoformat()}..{end.isoformat()}?base=EUR&symbols={','.join(currencies)}"
    req = urllib.request.Request(url, headers={"User-Agent": "gf-analytics"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    out = []
    for day, rates in data.get("rates", {}).items():
        d = dt.date.fromisoformat(day)
        for ccy, rate in rates.items():
            out.append((ccy, d, float(rate)))
    return out


def refresh_ecb(db: Database, since: dt.date, today: Optional[dt.date] = None) -> dict:
    """Incremental: fetch from the day after the last stored observation (or `since`)."""
    today = today or dt.date.today()
    last = db.fx_last_date("ecb", "EUR")
    start = (last + dt.timedelta(days=1)) if last else since
    if start > today:
        return {"fetched": 0, "from": None, "last": last.isoformat() if last else None}
    rows = fetch_frankfurter(start, today)
    db.upsert_fx("ecb", "EUR", rows)
    return {"fetched": len(rows), "from": start.isoformat(), "last": max((d for _, d, _ in rows), default=last)}


def load_fx(db: Database, provider: str) -> SeriesFx:
    if provider == "ecb":
        return SeriesFx("EUR", db.fx_rows("ecb", "EUR"), "ECB")
    if provider == "ghostfolio":
        pairs = {f"USD{c}" for c in ECB_CURRENCIES if c != "USD"} | {"USDEUR"}
        raw = db.ghostfolio_fx(pairs)
        series = {k.split(":", 1)[1][3:]: v for k, v in raw.items() if v}
        return SeriesFx("USD", series, "Ghostfolio/Yahoo")
    raise FxError(f"unknown FX provider {provider}")
