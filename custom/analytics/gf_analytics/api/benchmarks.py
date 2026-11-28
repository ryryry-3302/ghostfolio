"""Benchmark comparison endpoints (method A: time-weighted, method B: cash-flow-matched)."""

from __future__ import annotations

import datetime as dt
import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..core.benchmark import SimulationConfig, opening_flow, simulate, total_return_returns_reporting
from ..core.performance import period_metrics, report
from ..core.twr import annualize, chain, index_series
from ..data.fx import load_fx
from ..data.market import MarketStore, quality_checks

log = logging.getLogger("gf_analytics")


def make_router(db, current_user, build_valuation, since: dt.date) -> APIRouter:
    router = APIRouter()
    store = MarketStore(db)
    state = {"last_attempt": 0.0}

    def maybe_refresh(force: bool = False) -> Optional[list]:
        now = dt.datetime.now().timestamp()
        if not force and now - state["last_attempt"] < 6 * 3600:
            return None
        state["last_attempt"] = now
        res = store.refresh_all(since)
        log.warning("benchmark refresh: %s", [(r["id"], r.get("stored"), r.get("error")) for r in res])
        return res

    router.maybe_refresh = maybe_refresh  # used at startup

    @router.get("/api/benchmarks")
    def compare(start: Optional[dt.date] = None, end: Optional[dt.date] = None,
                currency: Literal["SGD", "USD"] = "SGD", fx: Literal["ecb", "ghostfolio"] = "ecb",
                ids: Optional[str] = None, fee_fixed: float = Query(0.0, ge=0, le=100),
                fee_pct: float = Query(0.0, ge=0, le=0.05), fractional: bool = True,
                dividends: Literal["reinvest", "cash"] = "reinvest", user: str = Depends(current_user)):
        maybe_refresh()
        end = min(end or dt.date.today(), dt.date.today())
        start = start or dt.date(1970, 1, 1)
        if start >= end:
            raise HTTPException(400, "start must be before end")
        actual_v = build_valuation(user, currency, fx, end, None)
        actual = report(actual_v, start, end)
        s = actual["summary"]
        if not s:
            raise HTTPException(404, "no portfolio data in this period")
        p_start, p_end = dt.date.fromisoformat(s["start"]), dt.date.fromisoformat(s["end"])
        inception = s["value_start"] == 0
        fxf = load_fx(db, fx)

        all_flows = [f for f in db.flows_for_engine(user) if f.kind in ("DEPOSIT", "WITHDRAWAL")]
        if inception:
            flows, tr_from = all_flows, p_start - dt.timedelta(days=1)
        else:
            flows = opening_flow(s["value_start"], p_start, currency) + [f for f in all_flows if f.date > p_start]
            tr_from = p_start

        dates = [dt.date.fromisoformat(p["date"]) for p in actual["series"]]
        wanted = set(ids.split(",")) if ids else None
        gf_prices_cache = {}
        results = []
        for b in store.benchmarks():
            if wanted and b["id"] not in wanted:
                continue
            series, adj, meta = store.series(b)
            cfg = SimulationConfig(withholding_tax=b["withholding_tax"], fee_fixed=fee_fixed, fee_pct=fee_pct,
                                   fractional=fractional, dividend_policy=dividends)
            sim = simulate(flows, series, cfg, fxf, currency, p_end)
            m = period_metrics(sim, (flows[0].date if flows else p_start) - dt.timedelta(days=1), p_end)
            row = m.as_dict() if m else {}
            if m and not inception:  # present the opening value separately from contributions
                row["value_start"] = s["value_start"]
                row["deposits"] -= s["value_start"]
                row["net_flows"] -= s["value_start"]
                row["start"] = s["start"]
            tr = total_return_returns_reporting(series, b["withholding_tax"], fxf, currency, tr_from, p_end)
            tr_cum = chain(tr, tr_from, p_end)
            days_span = (p_end - p_start).days
            key = f"YAHOO:{b['symbol']}"
            if key not in gf_prices_cache:
                gf_prices_cache[key] = db.prices({key}).get(key) or None
            sim_by_day = {d.date: d.total for d in sim.days}
            tr_index = index_series({d: r for d, r in tr.items() if d > tr_from}, dates)
            results.append({
                "id": b["id"], "name": b["name"], "symbol": b["symbol"], "currency": b["currency"],
                "withholding_tax": b["withholding_tax"], "accumulating": b["accumulating"],
                "description": b["description"],
                "simulation": row,
                "simulation_details": {k: round(v, 4) for k, v in sim.positions.items()},
                "twr_method_a": {"cumulative": tr_cum, "annualized": annualize(tr_cum, days_span)},
                "vs_actual": None if not m else {
                    "value_difference": s["value_end"] - m.value_end,
                    "xirr_difference_pp": (None if s["xirr"] is None or m.xirr is None else (s["xirr"] - m.xirr) * 100),
                    "relative_value": s["value_end"] / m.value_end - 1 if m.value_end else None,
                    "twr_difference_pp": (None if s["twr_cumulative"] is None or tr_cum is None
                                          else (s["twr_cumulative"] - tr_cum) * 100)},
                "series": {"value": [round(sim_by_day.get(d, 0.0), 2) for d in dates],
                           "twr_index": [round(x, 4) for x in tr_index]},
                "data": meta,
                "warnings": sim.warnings + quality_checks(b, series, adj, tr_from, p_end, gf_prices_cache[key]),
            })
        return {
            "params": {"start": s["start"], "end": s["end"], "currency": currency, "fx": fx, "fee_fixed": fee_fixed,
                       "fee_pct": fee_pct, "fractional": fractional, "dividends": dividends,
                       "opening_value": None if inception else s["value_start"]},
            "dates": [d.isoformat() for d in dates],
            "actual": {"summary": s, "value": [p["value"] for p in actual["series"]],
                       "net_invested": [p["net_invested"] for p in actual["series"]],
                       "twr_index": [p["twr_index"] for p in actual["series"]], "warnings": actual["warnings"]},
            "benchmarks": results,
        }

    @router.get("/api/benchmarks/meta")
    def meta(user: str = Depends(current_user)):
        out = []
        for b in store.benchmarks(only_enabled=False):
            _, _, m = store.series(b)
            out.append({**b, "data": m})
        return {"benchmarks": out}

    @router.post("/api/benchmarks/refresh")
    def refresh(user: str = Depends(current_user)):
        return {"results": maybe_refresh(force=True)}

    class ManualPrice(BaseModel):
        date: dt.date
        close: float = Field(gt=0)
        note: Optional[str] = Field(default=None, max_length=300)

    class ManualPrices(BaseModel):
        prices: list[ManualPrice] = Field(min_length=1, max_length=20000)

    def _bench(bid: str) -> dict:
        b = next((x for x in store.benchmarks(only_enabled=False) if x["id"] == bid), None)
        if not b:
            raise HTTPException(404, "unknown benchmark")
        return b

    @router.post("/api/benchmarks/{bid}/prices")
    def add_manual(bid: str, body: ManualPrices, user: str = Depends(current_user)):
        """Manual corrections/replacements; they take precedence over provider data."""
        b = _bench(bid)
        n = store.upsert_manual_prices(b["symbol"], b["currency"], [(p.date, p.close, p.note) for p in body.prices])
        return {"stored": n}

    @router.delete("/api/benchmarks/{bid}/prices/{day}")
    def delete_manual(bid: str, day: dt.date, user: str = Depends(current_user)):
        if not store.delete_manual_price(_bench(bid)["symbol"], day):
            raise HTTPException(404, "no manual price for that date")
        return {"ok": True}

    router.store = store
    return router
