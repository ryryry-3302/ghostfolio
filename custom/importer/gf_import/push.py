"""Push normalized external cash flows (deposits) to the gf-analytics sidecar.

Idempotent: the sidecar replaces every flow whose source starts with SOURCE_PREFIX, so
re-running after editing the workbook or config refreshes imported rows without touching
flows added or edited manually in the dashboard (those have other sources).
Note: editing an imported flow in the dashboard keeps its source, so a later re-push
overwrites that edit; re-push only when the workbook is the newer truth.
"""

from __future__ import annotations

import csv
import http.cookiejar
import json
import os
import urllib.request
from pathlib import Path

SOURCE_PREFIX = "import: "


def run(config: dict, base: Path, *, url: str) -> dict:
    flows_csv = base / config["paths"]["normalized"] / "cash_flows.csv"
    with flows_csv.open() as f:
        rows = list(csv.DictReader(f))
    account_id = config["account"]["id"]
    payload = {"source_prefix": SOURCE_PREFIX, "cash_flows": [{
        "date": r["date"], "amount": float(r["amount"]), "currency": r["currency"], "kind": r["kind"],
        "account_id": account_id, "date_is_estimated": r["date_is_estimated"].lower() == "true",
        "source": SOURCE_PREFIX + r["source"], "note": r["note"] or None,
    } for r in rows]}

    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    token = Path(os.path.expanduser(config["ghostfolio"]["token_file"])).read_text().strip()

    def post(path, body):
        req = urllib.request.Request(url.rstrip("/") + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with opener.open(req, timeout=60) as r:
            return json.load(r)

    post("/api/session", {"token": token})
    res = post("/api/cash-flows/import", payload)
    return {"pushed": res.get("imported"), "total_amount": round(sum(f["amount"] for f in payload["cash_flows"]), 2)}
