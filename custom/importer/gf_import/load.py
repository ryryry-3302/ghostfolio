"""Load the stage-1 import into Ghostfolio: base currency, dry run, import, splits."""

from __future__ import annotations

import json
from pathlib import Path

from .api import ApiError, Ghostfolio


def _summarize_dry_run(resp: dict) -> dict:
    acts = resp.get("activities", [])
    errors = [a for a in acts if a.get("error")]
    return {"activities": len(acts), "errors": [
        {"date": a.get("date"), "symbol": (a.get("assetProfile") or {}).get("symbol") or a.get("symbol"),
         "type": a.get("type"), "error": a.get("error")} for a in errors]}


def import_file(gf: Ghostfolio, payload: dict, *, apply: bool) -> dict:
    payload = {k: v for k, v in payload.items() if k != "meta"}  # endpoint rejects 'meta'
    dry = gf.post("/api/v1/import", payload, dryRun="true")
    summary = {"dry_run": _summarize_dry_run(dry)}
    if summary["dry_run"]["errors"]:
        summary["applied"] = False
        summary["reason"] = "dry run reported errors; nothing imported"
        return summary
    if apply:
        resp = gf.post("/api/v1/import", payload)
        summary["applied"] = True
        summary["imported_activities"] = len(resp.get("activities", []))
    else:
        summary["applied"] = False
    return summary


def ensure_splits(gf: Ghostfolio, splits: list[dict]) -> list[str]:
    out = []
    for s in splits:
        path = f"/api/v1/asset-profiles/{s['dataSource']}/{s['symbol']}/splits"
        try:
            gf.post(path, {"date": s["date"], "numerator": s["numerator"], "denominator": s["denominator"]})
            out.append(f"created split {s['symbol']} {s['numerator']}:{s['denominator']} on {s['date']}")
        except ApiError as e:
            if e.status in (400, 409) and ("exist" in e.body.lower() or "unique" in e.body.lower()):
                out.append(f"split {s['symbol']} on {s['date']} already exists")
            else:
                raise
    return out


def run(config: dict, base: Path, *, apply: bool, force: bool) -> dict:
    gf = Ghostfolio(config["ghostfolio"]["url"], config["ghostfolio"]["token_file"])
    payload = json.loads((base / config["paths"]["out"] / "ghostfolio-import-stage1.json").read_text())
    result: dict = {}

    accounts = gf.get("/api/v1/account").get("accounts", [])
    existing = [a for a in accounts if a["id"] == config["account"]["id"]]
    if existing and existing[0].get("activitiesCount", 0) > 0 and not force:
        return {"error": "account already has activities; refusing to import twice (use --force)"}
    if existing:
        payload = {**payload, "accounts": []}  # account exists; only add activities

    if apply:
        gf.put("/api/v1/user/setting", {"baseCurrency": config["base_currency"]})
        result["base_currency"] = config["base_currency"]
    result["import"] = import_file(gf, payload, apply=apply)
    if apply and result["import"].get("applied"):
        result["splits"] = ensure_splits(gf, config.get("splits", []))
    return result
