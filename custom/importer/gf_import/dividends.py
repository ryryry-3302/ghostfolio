"""Fill dividend gaps: merge provider dividend events with dividends recorded in the sheet.

Ghostfolio's dividend helper returns, per ex-date, the gross dividend per share and the quantity
held (split-adjusted). Each event is matched to a recorded dividend of the same symbol paid
within [ex-date - before, ex-date + after], preferring the closest amount (see match_dividends).
Matched events keep the recorded (actual, net) amount.
Unmatched events become estimated dividends: gross x (1 - withholding tax), dated on the ex-date
and tagged "Estimated dividend" so they can be reviewed or replaced with broker figures later.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from .api import Ghostfolio
from .build import load_securities, tag_id


def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(s[:10])


def match_dividends(events: list[dict], recorded: list[dict], window_days: int,
                    window_before_days: int = 0, withholding_tax: float = 0.0) -> tuple[list, list, list]:
    """Return (matched pairs, unmatched events, unmatched recorded). Inputs share one symbol.

    events:   [{"date": iso, "quantity": q, "unitPrice": gross_per_share}]
    recorded: [{"date": iso, "amount": net_amount}]
    Greedy in event-date order. Candidates are unused recorded dividends paid within
    [ex - window_before_days, ex + window_days] (a backward window tolerates provider ex-dates
    that are later than the real payment, seen for some SGX listings). Among candidates the one
    whose amount is closest to the expected net (q x gross x (1 - wht)) wins; date breaks ties.
    """
    used = set()
    matched, unmatched = [], []
    for ev in sorted(events, key=lambda e: e["date"]):
        ex = _d(ev["date"])
        lo, hi = ex - dt.timedelta(days=window_before_days), ex + dt.timedelta(days=window_days)
        expected = ev["quantity"] * ev["unitPrice"] * (1 - withholding_tax)
        cands = [(i, r) for i, r in enumerate(recorded) if i not in used and lo <= _d(r["date"]) <= hi]
        if cands:
            def score(c):
                amt = c[1]["amount"]
                rel = abs(amt - expected) / expected if expected > 0 else 0.0
                return (round(rel, 3), abs((_d(c[1]["date"]) - ex).days))
            i, r = min(cands, key=score)
            used.add(i)
            matched.append((ev, r))
        else:
            unmatched.append(ev)
    return matched, unmatched, [r for i, r in enumerate(recorded) if i not in used]


def run(config: dict, base: Path, *, apply: bool) -> dict:
    from .load import import_file

    out_dir = base / config["paths"]["out"]
    stage1 = json.loads((out_dir / "ghostfolio-import-stage1.json").read_text())
    window = int(config.get("dividends", {}).get("match_window_days", 60))
    window_before = int(config.get("dividends", {}).get("match_window_before_days", 45))
    securities = {s.symbol: s for s in load_securities(config).values()}
    account_id = config["account"]["id"]

    recorded_by_sym: dict[str, list] = {}
    for a in stage1["activities"]:
        if a["type"] == "DIVIDEND":
            recorded_by_sym.setdefault(a["symbol"], []).append(
                {"date": a["date"], "amount": a["quantity"] * a["unitPrice"], "quantity": a["quantity"]})

    gf = Ghostfolio(config["ghostfolio"]["url"], config["ghostfolio"]["token_file"])
    report, estimated = [], []
    for sym, sec in sorted(securities.items()):
        if sec.data_source != "YAHOO":
            continue
        events = [{"date": e["date"], "quantity": e["quantity"], "unitPrice": e["unitPrice"]}
                  for e in gf.get(f"/api/v1/import/dividends/YAHOO/{sym}").get("activities", [])
                  if e.get("quantity", 0) > 0]
        rec = recorded_by_sym.get(sym, [])
        matched, unmatched, orphan = match_dividends(events, rec, window, window_before, sec.withholding_tax)
        for ev in unmatched:
            net = ev["unitPrice"] * (1 - sec.withholding_tax)
            estimated.append({
                "accountId": account_id,
                "comment": (f"Estimated: provider ex-date dividend {ev['unitPrice']:.6g} {sec.currency}/share gross, "
                            f"net of {sec.withholding_tax:.0%} withholding tax; replace with broker figure if known"),
                "currency": sec.currency, "dataSource": "YAHOO", "date": ev["date"][:10] + "T00:00:00.000Z",
                "fee": 0, "quantity": ev["quantity"], "symbol": sym,
                "tags": [tag_id("Estimated dividend")],
                "type": "DIVIDEND", "unitPrice": net,
            })
        ratios = [r["amount"] / (ev["quantity"] * ev["unitPrice"]) for ev, r in matched if ev["unitPrice"] > 0]
        report.append({
            "symbol": sym, "withholding_tax": sec.withholding_tax, "provider_events": len(events),
            "matched_recorded": len(matched), "estimated_added": len(unmatched),
            "estimated_net_total": round(sum(e["quantity"] * e["unitPrice"] * (1 - sec.withholding_tax)
                                             for e in unmatched), 2),
            "recorded_unmatched": [{"date": r["date"][:10], "amount": round(r["amount"], 2)} for r in orphan],
            "recorded_to_gross_ratio": [round(x, 3) for x in ratios],
        })

    payload = {"accounts": [], "activities": estimated,
               "tags": [{"id": tag_id(n), "name": n} for n in ("Estimated dividend",)]}
    (out_dir / "ghostfolio-import-stage2-dividends.json").write_text(json.dumps(payload, indent=2))
    (out_dir / "dividends-report.json").write_text(json.dumps(report, indent=2))
    result = {"report": report, "estimated_count": len(estimated)}
    if estimated:
        result["import"] = import_file(gf, payload, apply=apply)
    return result
