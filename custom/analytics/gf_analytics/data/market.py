"""Benchmark market data: provider fetch, local cache, manual overrides, quality checks.

Provider "yahoo" uses Yahoo Finance's public chart endpoint (unofficial, no SLA). Everything
fetched is cached in analytics.price_observation / dividend_event / split_event with source and
retrieval time; analytics never call the provider at request time, so the cache keeps working if
the provider disappears. Refreshes are incremental (re-fetching a short overlap to pick up
revisions) and never delete data. Rows with provider 'manual' override provider rows.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import urllib.parse
import urllib.request
from typing import Optional

from ..core.benchmark import MarketSeries, total_return_returns
from ..core.twr import chain
from .db import Database

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/"
OVERLAP_DAYS = 10


def fetch_yahoo(symbol: str, start: dt.date, end: dt.date, timeout: int = 30) -> dict:
    p1 = int(dt.datetime(start.year, start.month, start.day, tzinfo=dt.timezone.utc).timestamp())
    p2 = int(dt.datetime(end.year, end.month, end.day, tzinfo=dt.timezone.utc).timestamp()) + 86400
    q = urllib.parse.urlencode({"period1": p1, "period2": p2, "interval": "1d", "events": "div,split",
                                "includeAdjustedClose": "true"})
    req = urllib.request.Request(YAHOO_CHART + urllib.parse.quote(symbol) + "?" + q,
                                 headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    res = (data.get("chart") or {}).get("result") or []
    if not res:
        raise RuntimeError(f"no data for {symbol}: {(data.get('chart') or {}).get('error')}")
    res = res[0]
    meta = res.get("meta", {})
    offset = int(meta.get("gmtoffset") or 0)
    to_date = lambda ts: dt.datetime.fromtimestamp(int(ts) + offset, dt.timezone.utc).date()
    closes = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    adj = ((res.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose")) or [None] * len(closes)
    prices = [(to_date(ts), c, a) for ts, c, a in zip(res.get("timestamp") or [], closes, adj) if c]
    ev = res.get("events") or {}
    divs = [(to_date(v["date"]), float(v["amount"])) for v in (ev.get("dividends") or {}).values()]
    splits = [(to_date(v["date"]), float(v["numerator"]) / float(v["denominator"]))
              for v in (ev.get("splits") or {}).values() if v.get("denominator")]
    return {"currency": (meta.get("currency") or "").upper(), "exchange": meta.get("exchangeName"),
            "prices": prices, "dividends": divs, "splits": splits}


class MarketStore:
    def __init__(self, db: Database):
        self.db = db

    def benchmarks(self, only_enabled: bool = True) -> list[dict]:
        with self.db.connect() as c:
            rows = c.execute("SELECT * FROM analytics.benchmark" + (" WHERE enabled" if only_enabled else "")
                             + " ORDER BY sort_order").fetchall()
        for r in rows:
            r["withholding_tax"] = float(r["withholding_tax"])
            r["currency"] = r["currency"].strip()
        return rows

    def last_price_date(self, provider: str, symbol: str) -> Optional[dt.date]:
        with self.db.connect() as c:
            r = c.execute("SELECT max(date) AS d FROM analytics.price_observation WHERE provider=%s AND symbol=%s",
                          (provider, symbol)).fetchone()
        return r["d"]

    def refresh(self, bench: dict, since: dt.date, today: Optional[dt.date] = None) -> dict:
        today = today or dt.date.today()
        last = self.last_price_date(bench["provider"], bench["symbol"])
        start = (last - dt.timedelta(days=OVERLAP_DAYS)) if last else since
        data = fetch_yahoo(bench["symbol"], start, today)
        issues = []
        if data["currency"] and data["currency"] != bench["currency"]:
            issues.append(f"provider currency {data['currency']} differs from configured {bench['currency']}; "
                          "prices NOT stored")
            return {"id": bench["id"], "stored": 0, "issues": issues}
        with self.db.connect() as c, c.transaction():
            with c.cursor() as cur:
                cur.executemany(
                    """INSERT INTO analytics.price_observation (provider, symbol, date, close, adj_close, currency)
                       VALUES (%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (provider, symbol, date) DO UPDATE
                         SET close=EXCLUDED.close, adj_close=EXCLUDED.adj_close, retrieved_at=now()""",
                    [(bench["provider"], bench["symbol"], d, c_, a, bench["currency"]) for d, c_, a in data["prices"]])
                cur.executemany(
                    """INSERT INTO analytics.dividend_event (provider, symbol, ex_date, amount, currency)
                       VALUES (%s,%s,%s,%s,%s)
                       ON CONFLICT (provider, symbol, ex_date) DO UPDATE SET amount=EXCLUDED.amount, retrieved_at=now()""",
                    [(bench["provider"], bench["symbol"], d, a, bench["currency"]) for d, a in data["dividends"]])
                cur.executemany(
                    """INSERT INTO analytics.split_event (provider, symbol, date, ratio) VALUES (%s,%s,%s,%s)
                       ON CONFLICT (provider, symbol, date) DO UPDATE SET ratio=EXCLUDED.ratio, retrieved_at=now()""",
                    [(bench["provider"], bench["symbol"], d, r) for d, r in data["splits"]])
        return {"id": bench["id"], "from": start.isoformat(), "stored": len(data["prices"]),
                "dividends": len(data["dividends"]), "splits": len(data["splits"]), "issues": issues}

    def refresh_all(self, since: dt.date, pause: float = 1.0) -> list[dict]:
        out = []
        for b in self.benchmarks():
            try:
                out.append(self.refresh(b, since))
            except Exception as e:
                out.append({"id": b["id"], "error": f"{type(e).__name__}: {str(e)[:200]}"})
            time.sleep(pause)
        return out

    def series(self, bench: dict) -> tuple[MarketSeries, list[tuple[dt.date, float]], dict]:
        """MarketSeries (manual rows override provider rows) + adj_close series + metadata."""
        sym, prov = bench["symbol"], bench["provider"]
        with self.db.connect() as c:
            rows = c.execute(
                """SELECT DISTINCT ON (date) date, close, adj_close, provider, retrieved_at
                   FROM analytics.price_observation WHERE symbol=%s AND provider IN (%s, 'manual')
                   ORDER BY date, (provider = 'manual') DESC""", (sym, prov)).fetchall()
            divs = c.execute(
                """SELECT DISTINCT ON (ex_date) ex_date, amount FROM analytics.dividend_event
                   WHERE symbol=%s AND provider IN (%s, 'manual')
                   ORDER BY ex_date, (provider = 'manual') DESC""", (sym, prov)).fetchall()
        closes = [(r["date"], float(r["close"])) for r in rows]
        adj = [(r["date"], float(r["adj_close"])) for r in rows if r["adj_close"] is not None]
        meta = {"observations": len(rows), "manual": sum(1 for r in rows if r["provider"] == "manual"),
                "first": rows[0]["date"].isoformat() if rows else None,
                "last": rows[-1]["date"].isoformat() if rows else None,
                "retrieved_at": max((r["retrieved_at"] for r in rows), default=None)}
        if meta["retrieved_at"]:
            meta["retrieved_at"] = meta["retrieved_at"].isoformat(timespec="seconds")
        return MarketSeries(bench["currency"], closes, {r["ex_date"]: float(r["amount"]) for r in divs}), adj, meta

    def upsert_manual_prices(self, symbol: str, currency: str, rows: list[tuple[dt.date, float, Optional[str]]]) -> int:
        with self.db.connect() as c, c.transaction():
            with c.cursor() as cur:
                cur.executemany(
                    """INSERT INTO analytics.price_observation (provider, symbol, date, close, currency, note)
                       VALUES ('manual', %s, %s, %s, %s, %s)
                       ON CONFLICT (provider, symbol, date) DO UPDATE
                         SET close=EXCLUDED.close, note=EXCLUDED.note, retrieved_at=now()""",
                    [(symbol, d, p, currency, n) for d, p, n in rows])
        return len(rows)

    def delete_manual_price(self, symbol: str, day: dt.date) -> bool:
        with self.db.connect() as c:
            return c.execute("DELETE FROM analytics.price_observation WHERE provider='manual' AND symbol=%s AND date=%s",
                             (symbol, day)).rowcount == 1

    def export_rows(self) -> list[dict]:
        with self.db.connect() as c:
            return c.execute("""SELECT provider, symbol, date, close, adj_close, currency, retrieved_at, note
                                FROM analytics.price_observation ORDER BY symbol, date, provider""").fetchall()

    def export_dividends(self) -> list[dict]:
        with self.db.connect() as c:
            return c.execute("""SELECT provider, symbol, ex_date, amount, currency, retrieved_at, note
                                FROM analytics.dividend_event ORDER BY symbol, ex_date""").fetchall()


def quality_checks(bench: dict, series: MarketSeries, adj: list[tuple[dt.date, float]],
                   start: dt.date, end: dt.date,
                   ghostfolio_closes: Optional[list[tuple[dt.date, float]]] = None) -> list[str]:
    """Missing data, suspicious moves, currency/scale inconsistencies, double-count guard."""
    out = []
    closes = [(d, p) for d, p in series.closes if start - dt.timedelta(days=7) <= d <= end]
    if not closes:
        return [f"{bench['symbol']}: no prices in the selected period"]
    if closes[0][0] > start + dt.timedelta(days=7):
        out.append(f"{bench['symbol']}: prices only from {closes[0][0]}")
    if (end - closes[-1][0]).days > 5:
        out.append(f"{bench['symbol']}: latest price is {closes[-1][0]} (stale)")
    gaps = [(a, b) for (a, _), (b, _) in zip(closes, closes[1:]) if (b - a).days > 5]
    if gaps:
        out.append(f"{bench['symbol']}: {len(gaps)} gap(s) > 5 days, e.g. {gaps[0][0]} → {gaps[0][1]}")
    jumps = [(b, p1 / p0 - 1) for (a, p0), (b, p1) in zip(closes, closes[1:])
             if abs(p1 / p0 - 1) > 0.15 and series.dividends.get(b, 0) < 0.1 * p0]
    if jumps:
        d, r = jumps[0]
        out.append(f"{bench['symbol']}: {len(jumps)} daily move(s) > 15%, e.g. {d} {r:+.1%} (check for unrecorded splits)")
    if bench["accumulating"] and any(start <= d <= end for d in series.dividends):
        out.append(f"{bench['symbol']}: accumulating fund but dividends present in data; check share class")
    if ghostfolio_closes:
        gf = dict(ghostfolio_closes)
        ratios = [p / gf[d] for d, p in closes if d in gf and gf[d] > 0]
        if ratios:
            med = sorted(ratios)[len(ratios) // 2]
            if abs(med - 1) > 0.02:
                out.append(f"{bench['symbol']}: prices differ from Ghostfolio's by a factor of {med:.3f} "
                           "(currency or GBp/GBP scale mismatch?)")
    # Double-count / missing-dividend guard: gross total return from closes + dividends must match
    # the provider's dividend-adjusted close over exactly the same window.
    a = [(d, p) for d, p in adj if d <= end]
    a0 = [x for x in a if x[0] <= start] or a[:1]
    if len(a) > 1 and a0:
        d0, p0 = a0[-1]
        d1, p1 = a[-1]
        if d1 > d0:
            gross = (chain(total_return_returns(series, 0.0), d0, d1) or 0.0) + 1.0
            diff = gross / (p1 / p0) - 1
            if abs(diff) > 0.005:
                out.append(f"{bench['symbol']}: gross total return differs from the provider's adjusted close by "
                           f"{diff:+.2%} over {d0}..{d1} (possible missing or duplicated dividends)")
    return out
