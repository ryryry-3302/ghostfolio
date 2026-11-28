"""Validate the imported portfolio against the legacy spreadsheets.

Checks
1. Open-position quantities in Ghostfolio vs quantities recomputed from the sheet
   (which were already checked against the sheet's Stock Summary in the build step).
2. Ghostfolio's daily portfolio value (base currency, securities only) vs the sheet's
   point-in-time daily SGD snapshots and month-end values from the goals workbook.
   Differences are expected from FX source/timing and from snapshot timing; the report
   gives the distribution so outliers stand out.
"""

from __future__ import annotations

import bisect
import csv
import json
import statistics
from pathlib import Path

from .api import Ghostfolio


def _read_csv(path: Path) -> list[dict]:
    with path.open() as f:
        return list(csv.DictReader(f))


def _series_diff(gf_series: dict[str, float], ref: list[dict]) -> dict:
    dates = sorted(gf_series)
    diffs = []
    for r in ref:
        d = r["date"]
        i = bisect.bisect_right(dates, d) - 1  # last Ghostfolio point on/before the reference date
        if i < 0:
            continue
        gv, rv = gf_series[dates[i]], float(r["value"])
        if rv <= 0:
            continue
        diffs.append({"date": d, "ghostfolio_date": dates[i], "ghostfolio": round(gv, 2),
                      "sheet": round(rv, 2), "pct": round((gv - rv) / rv * 100, 2)})
    if not diffs:
        return {"points": 0}
    pcts = [abs(x["pct"]) for x in diffs]
    # Ghostfolio's chart is downsampled; comparisons against an earlier chart point are noisy,
    # so also report statistics for exact-date pairs only.
    exact = [x for x in diffs if x["date"] == x["ghostfolio_date"]]
    ex_p = sorted(abs(x["pct"]) for x in exact)
    exact_stats = {"points": len(exact)} if not exact else {
        "points": len(exact), "median_abs_pct": round(statistics.median(ex_p), 2),
        "p90_abs_pct": round(ex_p[int(0.9 * (len(ex_p) - 1))], 2), "max_abs_pct": round(ex_p[-1], 2),
        "within_2pct_share": round(sum(p <= 2 for p in ex_p) / len(ex_p), 3),
        "worst": sorted(exact, key=lambda x: -abs(x["pct"]))[:8],
    }
    return {
        "exact_date": exact_stats,
        "points": len(diffs),
        "median_abs_pct": round(statistics.median(pcts), 2),
        "p90_abs_pct": round(sorted(pcts)[int(0.9 * (len(pcts) - 1))], 2),
        "max_abs_pct": round(max(pcts), 2),
        "worst": sorted(diffs, key=lambda x: -abs(x["pct"]))[:8],
        "by_year_end": [x for x in diffs if x["date"][5:] in ("12-31",)],
        "latest": diffs[-1],
    }


def run(config: dict, base: Path) -> dict:
    out_dir = base / config["paths"]["out"]
    norm = base / config["paths"]["normalized"]
    gf = Ghostfolio(config["ghostfolio"]["url"], config["ghostfolio"]["token_file"])
    result: dict = {}

    # 1. Quantities
    expected = {r["symbol"]: r["import_units"] for r in json.loads((out_dir / "holdings-vs-sheet.json").read_text())}
    holdings = gf.get("/api/v1/portfolio/holdings").get("holdings", [])
    actual = {(h.get("assetProfile") or h)["symbol"]: h.get("quantity", 0) for h in holdings}
    qty = []
    for sym in sorted(set(expected) | set(actual)):
        e, a = expected.get(sym, 0.0), actual.get(sym, 0.0)
        if e == 0 and a == 0:
            continue
        qty.append({"symbol": sym, "expected": e, "ghostfolio": a, "match": abs(e - a) < 1e-4})
    result["quantities"] = qty

    # 2. Value series (net worth = securities value; no cash balances are imported yet)
    perf = gf._request("GET", "/api/v2/portfolio/performance?range=max", timeout=600)
    chart = perf.get("chart", [])
    series = {c["date"][:10]: c.get("netWorth", c.get("value", 0)) for c in chart if c.get("netWorth") is not None}
    result["chart_points"] = len(series)
    result["performance_summary"] = {k: v for k, v in (perf.get("performance") or {}).items()
                                     if isinstance(v, (int, float))}
    result["vs_daily_snapshots"] = _series_diff(series, _read_csv(norm / "valuations_daily.csv"))
    result["vs_month_end_values"] = _series_diff(series, _read_csv(norm / "valuations_monthly.csv"))
    (out_dir / "validation-report.json").write_text(json.dumps(result, indent=2))
    return result
