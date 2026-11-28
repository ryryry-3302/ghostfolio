"""Transform normalized spreadsheet transactions into a Ghostfolio import file.

Design notes
- Rows are re-sorted by date; within a day the original sheet order is kept and encoded as a
  seconds offset, because Ghostfolio breaks same-timestamp ties by random id (a same-day
  buy+sell could otherwise be processed sell-first).
- Splits come from configuration (dated per the market-data provider), not from the sheet's
  "Split" rows, because Ghostfolio adjusts activities before the split date and Yahoo prices are
  adjusted at the real split date.
- Recorded dividends keep their cash amount; quantity is set to the position held so that
  per-share figures are meaningful.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

TAG_NAMESPACE = uuid.UUID("5b4f1a52-7c55-4d0e-9a5e-3c0f2d0b6a11")


def tag_id(name: str) -> str:
    """Deterministic tag ids so repeated builds produce identical files."""
    return str(uuid.uuid5(TAG_NAMESPACE, name))


@dataclass
class Security:
    key: str
    symbol: str
    data_source: str
    currency: str
    withholding_tax: float
    manual_profile: dict | None = None


@dataclass
class BuildResult:
    import_file: dict
    issues: list[dict] = field(default_factory=list)
    positions: dict = field(default_factory=dict)
    cost_basis: dict = field(default_factory=dict)


def load_securities(config: dict) -> dict[str, Security]:
    out = {}
    for name, spec in config["securities"].items():
        out[name.strip().lower()] = Security(
            key=name, symbol=spec["symbol"], data_source=spec.get("dataSource", "YAHOO"),
            currency=spec["currency"], withholding_tax=float(spec.get("withholdingTax", 0.0)),
            manual_profile=spec.get("manualProfile"))
    return out


def read_transactions(path: Path) -> list[dict]:
    with path.open() as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["source_row"] = int(r["source_row"])
        for k in ("units", "price", "fee", "split_ratio"):
            r[k] = float(r[k]) if r[k] not in ("", None) else None
    return rows


def _iso(date: str, seq: int) -> str:
    return f"{date}T00:00:{seq:02d}.000Z"


def build(config: dict, transactions: list[dict]) -> BuildResult:
    securities = load_securities(config)
    account = config["account"]
    overrides = {(o["sheet"], int(o["row"])): o for o in config.get("overrides", [])}
    splits = defaultdict(list)
    for s in config.get("splits", []):
        splits[s["symbol"]].append((s["date"], s["numerator"] / s["denominator"]))
    tags_used: set[str] = set()
    issues: list[dict] = []

    def issue(level, row, message):
        issues.append({"level": level, "sheet": row["source_sheet"] if row else "",
                       "row": row["source_row"] if row else "", "message": message})

    # Detect out-of-order rows (informational) before sorting.
    last = {}
    for r in transactions:
        prev = last.get(r["source_sheet"])
        if prev and r["date"] < prev:
            issue("info", r, f"out of date order in sheet (date {r['date']} after {prev}); re-sorted")
        last[r["source_sheet"]] = r["date"]

    sheet_rank = {s: i for i, s in enumerate(config["sources"]["transaction_sheets"])}
    workbook = config["sources"].get("portfolio_workbook", "workbook").replace("\\", "/").rsplit("/", 1)[-1]
    ordered = sorted(transactions, key=lambda r: (r["date"], sheet_rank.get(r["source_sheet"], 99), r["source_row"]))

    positions: dict[str, float] = defaultdict(float)
    cost: dict[str, float] = defaultdict(float)  # average-cost incl. fees, replicates the sheet
    applied_splits: dict[str, set] = defaultdict(set)
    seq_by_date: dict[str, int] = defaultdict(int)
    activities = []

    def apply_splits(symbol: str, up_to_date: str):
        for sdate, factor in splits.get(symbol, []):
            if sdate <= up_to_date and sdate not in applied_splits[symbol]:
                positions[symbol] *= factor
                applied_splits[symbol].add(sdate)

    for r in ordered:
        sec = securities.get(r["name"].lower())
        if sec is None:
            issue("error", r, f"unmapped security name '{r['name']}'")
            continue
        sym = sec.symbol
        apply_splits(sym, r["date"])
        typ = r["type"].lower()
        ov = overrides.get((r["source_sheet"], r["source_row"]), {})
        tags = ["Spreadsheet import"] + ov.get("tags", [])
        comment = f"{workbook} › {r['source_sheet']} row {r['source_row']}"
        if ov.get("comment"):
            comment += f" | {ov['comment']}"
        if r["remarks"]:
            comment += f" | {r['remarks']}"

        if typ == "split":
            configured = [d for d, _ in splits.get(sym, [])]
            issue("info", r, f"sheet split row (ratio {r['split_ratio']}) ignored; "
                             f"configured split dates for {sym}: {configured or 'none'}")
            continue

        units, price, fee = r["units"], r["price"], r["fee"] or 0.0
        if typ in ("buy", "sell"):
            if units is None or price is None:
                issue("error", r, "buy/sell without units or price")
                continue
            if typ == "buy":
                if price == 0:
                    tags.append("Promotional share")
                    issue("info", r, f"zero-cost buy of {units} {sym} kept as $0 buy (promotional share)")
                positions[sym] += units
                cost[sym] += units * price + fee
            else:
                if units > positions[sym] + 1e-9:
                    issue("error", r, f"sell of {units} {sym} exceeds position {positions[sym]:.6f}")
                held = positions[sym]
                cost[sym] -= (units / held) * cost[sym] if held > 0 else 0
                positions[sym] -= units
                if abs(positions[sym]) < 1e-9:
                    positions[sym] = 0.0
                    cost[sym] = 0.0
            gf_type = typ.upper()
            quantity, unit_price = units, price
        elif typ == "div":
            amount = (units or 0) * (price or 0)
            if amount <= 0:
                issue("warning", r, "dividend with non-positive amount skipped")
                continue
            held = positions[sym]
            if held <= 0:
                issue("warning", r, f"dividend recorded while position in {sym} is 0; quantity set to 1")
                held = 1.0
            gf_type, quantity, unit_price, fee = "DIVIDEND", round(held, 8), amount / held, 0.0
            tags.append("Recorded dividend")
        else:
            issue("error", r, f"unknown type '{r['type']}'")
            continue

        seq = seq_by_date[r["date"]]
        seq_by_date[r["date"]] += 1
        if seq > 59:
            issue("error", r, "more than 60 activities on one day; ordering offset overflow")
        tags_used.update(tags)
        activities.append({
            "accountId": account["id"],
            "comment": comment,
            "currency": sec.currency,
            "dataSource": sec.data_source,
            "date": _iso(r["date"], seq),
            "fee": round(fee, 6),
            "quantity": quantity,
            "symbol": sym,
            "tags": [tag_id(t) for t in sorted(set(tags))],
            "type": gf_type,
            "unitPrice": unit_price,
        })

    # Apply any remaining splits up to today for final positions.
    today = dt.date.today().isoformat()
    for sym in list(positions):
        apply_splits(sym, today)

    manual_profiles = []
    seen = set()
    for sec in securities.values():
        if sec.data_source == "MANUAL" and sec.symbol not in seen:
            seen.add(sec.symbol)
            mp = sec.manual_profile or {}
            manual_profiles.append({
                "assetClass": mp.get("assetClass"), "assetSubClass": mp.get("assetSubClass"),
                "comment": mp.get("comment"), "countries": [], "currency": sec.currency,
                "dataSource": "MANUAL", "holdings": [], "isActive": True,
                "marketData": mp.get("marketData", []), "name": mp.get("name", sec.symbol),
                "sectors": [], "symbol": sec.symbol,
            })

    import_file = {
        "meta": {"date": dt.datetime.now(dt.timezone.utc).isoformat(), "version": "custom-importer"},
        "accounts": [{
            "balances": [], "comment": account.get("comment"), "currency": account["currency"],
            "id": account["id"], "isExcluded": False, "name": account["name"], "platformId": None,
        }],
        "assetProfiles": manual_profiles,
        "platforms": [],
        "tags": [{"id": tag_id(t), "name": t} for t in sorted(tags_used | {"Estimated dividend"})],
        "activities": activities,
    }
    return BuildResult(import_file, issues,
                       {k: round(v, 6) for k, v in positions.items()},
                       {k: round(v, 4) for k, v in cost.items()})


def compare_with_sheet(result: BuildResult, config: dict, sheet_holdings_csv: Path) -> list[dict]:
    """Compare recomputed units/cost per security with the sheet's Stock Summary."""
    securities = load_securities(config)
    with sheet_holdings_csv.open() as f:
        sheet = list(csv.DictReader(f))
    agg = defaultdict(lambda: [0.0, 0.0])
    for h in sheet:
        sec = securities.get(h["name"].lower())
        if not sec:
            continue
        agg[sec.symbol][0] += float(h["units"] or 0)
        agg[sec.symbol][1] += float(h["cost"] or 0)
    rows = []
    for sym in sorted(set(agg) | set(result.positions)):
        su, sc = agg.get(sym, (0.0, 0.0))
        mu, mc = result.positions.get(sym, 0.0), result.cost_basis.get(sym, 0.0)
        rows.append({"symbol": sym, "sheet_units": round(su, 6), "import_units": mu,
                     "units_match": abs(su - mu) < 1e-4, "sheet_cost": round(sc, 2),
                     "import_cost": round(mc, 2), "cost_match": abs(sc - mc) < 0.05})
    return rows


def run(config: dict, base: Path) -> dict:
    norm = base / config["paths"]["normalized"]
    out = base / config["paths"]["out"]
    out.mkdir(parents=True, exist_ok=True)
    result = build(config, read_transactions(norm / "transactions.csv"))
    (out / "ghostfolio-import-stage1.json").write_text(json.dumps(result.import_file, indent=2))
    comparison = compare_with_sheet(result, config, norm / "sheet_holdings.csv")
    (out / "build-issues.json").write_text(json.dumps(result.issues, indent=2))
    (out / "holdings-vs-sheet.json").write_text(json.dumps(comparison, indent=2))
    counts = defaultdict(int)
    for a in result.import_file["activities"]:
        counts[a["type"]] += 1
    return {"activities": dict(counts), "issues": result.issues, "comparison": comparison}
