"""Extract raw records from the legacy Google Sheets exports into normalized CSVs.

Only user-entered columns are read. Derived columns (cumulative units/cost, "Prev Row"
pointers, cash flow, yields) are ignored and recomputed downstream, because several of
them are fragile (hand-maintained row pointers, unsorted rows, cost converted at today's FX).
"""

from __future__ import annotations

import csv
import datetime as dt
import re
from pathlib import Path

import openpyxl

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

TRANSACTION_FIELDS = [
    "source_sheet", "source_row", "date", "type", "name", "units", "price", "fee",
    "split_ratio", "remarks",
]
CASH_FLOW_FIELDS = [
    "date", "amount", "currency", "kind", "account", "date_is_estimated", "source", "note",
]
VALUATION_FIELDS = ["date", "value", "cost", "currency", "source"]
SHEET_HOLDING_FIELDS = ["source_sheet", "name", "quote", "units", "cost"]


def _date(value) -> str | None:
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return None


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def extract_transactions(wb, sheets: list[str]) -> list[dict]:
    rows = []
    for sheet in sheets:
        ws = wb[sheet]
        for idx, r in enumerate(ws.iter_rows(min_row=2, max_col=19, values_only=True), start=2):
            date, typ, name = _date(r[0]), r[1], r[2]
            if date is None and typ is None and name is None:
                continue
            rows.append({
                "source_sheet": sheet,
                "source_row": idx,
                "date": date,
                "type": (typ or "").strip(),
                "name": (str(name).strip() if name is not None else ""),
                "units": _num(r[3]),
                "price": _num(r[4]),
                "fee": _num(r[5]),
                "split_ratio": _num(r[6]),
                "remarks": (r[18] or "") if len(r) > 18 else "",
            })
    return rows


def extract_sheet_holdings(wb, sheets: list[str]) -> list[dict]:
    """Per-security summary (name, quote, units, cost) used only for validation."""
    out = []
    for sheet in sheets:
        ws = wb[sheet]
        for r in ws.iter_rows(min_row=2, max_col=13, values_only=True):
            if not r[1]:
                continue
            out.append({
                "source_sheet": sheet,
                "name": str(r[1]).strip(),
                "quote": r[2] or "",
                "units": _num(r[11]),
                "cost": _num(r[12]),
            })
    return out


def extract_daily_valuations(wb, sheet: str, *, workbook: str, currency: str) -> list[dict]:
    out = []
    for r in wb[sheet].iter_rows(min_row=2, max_col=3, values_only=True):
        d, cost, value = _date(r[0]), _num(r[1]), _num(r[2])
        if d and value:
            out.append({"date": d, "value": value, "cost": cost, "currency": currency,
                        "source": f"{workbook} › {sheet} (point-in-time snapshot)"})
    return out


# Yearly sheets of the goals workbook: by default any "<name> <year>" tab; override with
# sources.goals_year_sheet_pattern (one capture group = the year).
DEFAULT_YEAR_SHEET_PATTERN = r"(?i).*?\s(\d{4})"


def _year_sheets(wb, pattern: str = DEFAULT_YEAR_SHEET_PATTERN) -> list[tuple[int, str]]:
    found = []
    for name in wb.sheetnames:
        m = re.fullmatch(pattern, name.strip())
        if m:
            found.append((int(m.group(1)), name))
    return sorted(found)


def _row_by_label(ws, label: str) -> int | None:
    for row in range(1, ws.max_row + 1):
        v = ws.cell(row, 1).value
        if isinstance(v, str) and v.strip().lower() == label.lower():
            return row
    return None


def extract_goals(wb_values, wb_formulas, *, deposit_label: str, value_label: str,
                  day_of_month: int, account: str, workbook: str = "goals workbook", currency: str = "SGD",
                  year_sheet_pattern: str = DEFAULT_YEAR_SHEET_PATTERN) -> tuple[list[dict], list[dict], list[str]]:
    """Monthly deposits (row 'Investment deposit') and month-end values ('Investment value')."""
    deposits, valuations, notes = [], [], []
    for year, sheet in _year_sheets(wb_values, year_sheet_pattern):
        ws, wf = wb_values[sheet], wb_formulas[sheet]
        dep_row, val_row = _row_by_label(ws, deposit_label), _row_by_label(ws, value_label)
        if dep_row is None:
            notes.append(f"{sheet}: no '{deposit_label}' row")
        for m in range(12):
            col = m + 2
            cell = f"{openpyxl.utils.get_column_letter(col)}{dep_row}"
            if dep_row:
                amount = _num(ws.cell(dep_row, col).value)
                if amount:
                    formula = wf.cell(dep_row, col).value
                    note = f"formula {formula}" if isinstance(formula, str) and formula.startswith("=") else ""
                    deposits.append({
                        "date": dt.date(year, m + 1, day_of_month).isoformat(),
                        "amount": round(amount, 2),
                        "currency": currency,
                        "kind": "DEPOSIT",
                        "account": account,
                        "date_is_estimated": "true",
                        "source": f"{workbook} › {sheet}!{cell} ({MONTHS[m]} {year})",
                        "note": note,
                    })
            if val_row:
                value = _num(ws.cell(val_row, col).value)
                if value:
                    nxt = dt.date(year + (m == 11), (m + 1) % 12 + 1, 1)
                    valuations.append({
                        "date": (nxt - dt.timedelta(days=1)).isoformat(),
                        "value": round(value, 2), "cost": "", "currency": currency,
                        "source": f"{workbook} › {sheet} '{value_label}' {MONTHS[m]} {year}",
                    })
    return deposits, valuations, notes


def write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def run(config: dict, base: Path) -> dict:
    src = config["sources"]
    portfolio = base / src["portfolio_workbook"]
    goals = base / src["goals_workbook"]
    out = base / config["paths"]["normalized"]

    wb = openpyxl.load_workbook(portfolio, data_only=True)
    tx = extract_transactions(wb, src["transaction_sheets"])
    holdings = extract_sheet_holdings(wb, src["summary_sheets"])
    ccy = config.get("base_currency", "SGD")
    daily = extract_daily_valuations(wb, src["daily_valuation_sheet"], workbook=portfolio.name, currency=ccy)

    gv = openpyxl.load_workbook(goals, data_only=True)
    gf = openpyxl.load_workbook(goals, data_only=False)
    dep_cfg = config["deposits"]
    deposits, monthly, notes = extract_goals(
        gv, gf, deposit_label=dep_cfg["row_label"], value_label=dep_cfg["value_row_label"],
        day_of_month=dep_cfg["day_of_month"], account=config["account"]["name"], workbook=goals.name, currency=ccy,
        year_sheet_pattern=src.get("goals_year_sheet_pattern", DEFAULT_YEAR_SHEET_PATTERN))
    for extra in dep_cfg.get("extra", []):
        deposits.append({"kind": "DEPOSIT", "account": config["account"]["name"],
                         "currency": "SGD", **extra})
    deposits.sort(key=lambda r: r["date"])

    write_csv(out / "transactions.csv", TRANSACTION_FIELDS, tx)
    write_csv(out / "sheet_holdings.csv", SHEET_HOLDING_FIELDS, holdings)
    write_csv(out / "cash_flows.csv", CASH_FLOW_FIELDS, deposits)
    write_csv(out / "valuations_daily.csv", VALUATION_FIELDS, daily)
    write_csv(out / "valuations_monthly.csv", VALUATION_FIELDS, monthly)
    return {"transactions": len(tx), "sheet_holdings": len(holdings), "cash_flows": len(deposits),
            "deposit_total_sgd": round(sum(float(d["amount"]) for d in deposits), 2),
            "valuations_daily": len(daily), "valuations_monthly": len(monthly), "notes": notes}
