"""HTTP API + static dashboard.

Authentication reuses Ghostfolio: the user submits their Ghostfolio security token, which is
exchanged at Ghostfolio's /api/v1/auth/anonymous for a JWT. The JWT (signed with Ghostfolio's
JWT_SECRET_KEY, HS256) is kept in an HttpOnly cookie and verified locally on every request;
its `id` claim scopes all data to that Ghostfolio user. No tokens are logged.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal, Optional

import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from ..core.networth import DEFAULT_RETIREMENT_PATTERN, BalanceAccount, BalanceEntry, classify, net_worth
from ..core.performance import report
from ..core.reconcile import anchor_cash
from ..core.valuation import PriceBook, value_portfolio
from ..data.db import Database
from ..data.fx import FxError, load_fx, refresh_ecb
from .benchmarks import make_router

log = logging.getLogger("gf_analytics")
STATIC = Path(__file__).resolve().parent.parent / "static"
COOKIE = "gfa_session"

DATABASE_URL = os.environ["ANALYTICS_DATABASE_URL"]
JWT_SECRET = os.environ["JWT_SECRET_KEY"]
GHOSTFOLIO_URL = os.environ.get("GHOSTFOLIO_URL", "http://127.0.0.1:3335").rstrip("/")
FX_SINCE = dt.date.fromisoformat(os.environ.get("FX_SINCE", "2020-12-01"))
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"
# Balance-only accounts whose name matches this regex count as retirement (CPF, 401k, ...), others as cash.
RETIREMENT_PATTERN = os.environ.get("NETWORTH_RETIREMENT_PATTERN", DEFAULT_RETIREMENT_PATTERN)

db = Database(DATABASE_URL)
app = FastAPI(title="gf-analytics", docs_url=None, redoc_url=None, openapi_url=None)


@app.on_event("startup")
def startup() -> None:
    applied = db.migrate()
    if applied:
        log.warning("applied migrations: %s", applied)
    maybe_refresh_fx(force=True)


_last_fx_attempt = 0.0
FX_REFRESH_SECONDS = 6 * 3600


def maybe_refresh_fx(force: bool = False) -> None:
    """Incremental ECB refresh at most every 6 hours (lazily, on use). Failures are logged
    and the cached rates keep working; staleness shows up as carried-forward rates."""
    global _last_fx_attempt
    now = dt.datetime.now().timestamp()
    if not force and now - _last_fx_attempt < FX_REFRESH_SECONDS:
        return
    _last_fx_attempt = now
    try:
        log.warning("ECB FX refresh: %s", refresh_ecb(db, FX_SINCE))
    except Exception as e:  # network may be down; cached data still works
        log.warning("ECB FX refresh failed: %s", type(e).__name__)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'")
    path = request.url.path.removeprefix(request.scope.get("root_path", ""))
    if path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------- auth ----------------
def current_user(request: Request) -> str:
    # Either Ghostfolio's own JWT (Authorization header; same origin behind the gateway)
    # or the session cookie set by POST /api/session. Both are verified with JWT_SECRET_KEY.
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth[:7].lower() == "bearer " else request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "not signed in")
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "session invalid or expired")
    uid = claims.get("id")
    if not uid:
        raise HTTPException(401, "session invalid")
    return uid


class LoginBody(BaseModel):
    token: str = Field(min_length=10, max_length=512)


@app.post("/api/session")
def login(body: LoginBody, response: Response):
    req = urllib.request.Request(f"{GHOSTFOLIO_URL}/api/v1/auth/anonymous",
                                 data=json.dumps({"accessToken": body.token}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            auth = json.load(r)["authToken"]
    except urllib.error.HTTPError as e:
        raise HTTPException(401 if e.code in (401, 403) else 502, "Ghostfolio rejected the token"
                            if e.code in (401, 403) else "Ghostfolio unavailable")
    except Exception:
        raise HTTPException(502, "Ghostfolio unavailable")
    claims = jwt.decode(auth, JWT_SECRET, algorithms=["HS256"])
    max_age = max(60, int(claims.get("exp", 0) - dt.datetime.now().timestamp())) if claims.get("exp") else 30 * 86400
    response.set_cookie(COOKIE, auth, max_age=min(max_age, 30 * 86400), httponly=True,
                        samesite="strict", secure=COOKIE_SECURE, path="/")
    return {"ok": True}


@app.delete("/api/session")
def logout(response: Response):
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/health")
def health():
    return {"status": "OK"}


@app.get("/api/me")
def me(user: str = Depends(current_user)):
    return {"user_id": user, "accounts": db.accounts(user)}


# ---------------- performance ----------------
def anchor_broker_cash(user: str, v, acts, fx, currency: str):
    """Use actual broker cash (Ghostfolio balances of the accounts that hold trades) instead of the
    reconstructed estimate, from the first date on which every such account has a balance."""
    invest = {a.account_id for a in acts if a.account_id}
    if not invest:
        return v
    ccy = {a["id"]: (a["currency"] or currency) for a in db.accounts(user)}
    hist: dict[str, list[tuple[dt.date, float]]] = {}
    for r in db.account_balances(user):
        if r["account_id"] in invest:
            hist.setdefault(r["account_id"], []).append((r["date"], float(r["value"])))
    if set(hist) != invest:
        if hist:
            v.warnings.append("Broker cash balances are recorded for only some trading accounts; "
                              "using reconstructed cash until all of them have one.")
        return v
    begin = max(h[0][0] for h in hist.values())
    actual = {}
    for d in sorted({d for h in hist.values() for d, _ in h if d >= begin}):
        actual[d] = sum([x for dd, x in h if dd <= d][-1] * (1.0 if ccy[aid] == currency else fx(ccy[aid], currency, d))
                        for aid, h in hist.items())
    v2, records = anchor_cash(v, actual)
    if records:
        r = records[-1]
        v2.warnings.append(
            f"Broker cash uses the actual balances recorded on {r['date']} ({r['actual']:,.2f} {currency}) instead of the "
            f"reconstructed estimate ({r['reconstructed']:,.2f}); the difference ({r['difference']:+,.2f}, e.g. FX spreads, "
            f"fees or dividends missing from the records) applies from that date.")
    return v2


def build_valuation(user: str, currency: str, fx_provider: str, end: dt.date, account: Optional[str]):
    if fx_provider == "ecb":
        maybe_refresh_fx()
    acts = db.activities(user, end)
    symbols = {a.symbol for a in acts}
    try:
        fx = load_fx(db, fx_provider)
    except FxError as e:
        raise HTTPException(503, str(e))
    v = value_portfolio(acts, db.flows_for_engine(user), db.splits(symbols), PriceBook(db.prices(symbols)),
                        fx, currency, end, account_id=account)
    if account is None:
        v = anchor_broker_cash(user, v, acts, fx, currency)
    if getattr(fx, "missing", None):
        v.warnings.append(f"FX used earliest available rate for: {', '.join(sorted(fx.missing))}")
    names = db.symbol_names(symbols)
    for key, label in names.items():
        v.warnings = [w.replace(key, label) for w in v.warnings]
    v.positions = {names.get(k, k): q for k, q in v.positions.items()}
    return v


@app.get("/api/performance")
def performance(start: Optional[dt.date] = None, end: Optional[dt.date] = None,
                currency: Literal["SGD", "USD"] = "SGD", fx: Literal["ecb", "ghostfolio"] = "ecb",
                account: Optional[str] = None, user: str = Depends(current_user)):
    end = min(end or dt.date.today(), dt.date.today())
    start = start or dt.date(1970, 1, 1)
    if start >= end:
        raise HTTPException(400, "start must be before end")
    v = build_valuation(user, currency, fx, end, account)
    out = report(v, start, end)
    flows = db.cash_flows(user)
    out["params"] = {"start": start.isoformat(), "end": end.isoformat(), "currency": currency,
                     "fx": fx, "account": account}
    out["data_quality"] = {
        "estimated_flow_dates": sum(1 for f in flows if f["date_is_estimated"]),
        "flows": len(flows), "positions": {k: round(q, 6) for k, q in v.positions.items()}}
    return out


# ---------------- cash flows ----------------
class FlowBody(BaseModel):
    date: dt.date
    amount: float = Field(gt=0)
    currency: str = Field(min_length=3, max_length=3)
    kind: Literal["DEPOSIT", "WITHDRAWAL", "TRANSFER_IN", "TRANSFER_OUT"] = "DEPOSIT"
    account_id: Optional[str] = None
    transfer_group: Optional[str] = None
    date_is_estimated: bool = False
    source: Optional[str] = Field(default=None, max_length=300)
    note: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("currency")
    @classmethod
    def upper(cls, v: str) -> str:
        return v.upper()


class FlowPatch(BaseModel):
    date: Optional[dt.date] = None
    amount: Optional[float] = Field(default=None, gt=0)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    kind: Optional[Literal["DEPOSIT", "WITHDRAWAL", "TRANSFER_IN", "TRANSFER_OUT"]] = None
    account_id: Optional[str] = None
    date_is_estimated: Optional[bool] = None
    note: Optional[str] = Field(default=None, max_length=1000)


@app.get("/api/cash-flows")
def list_flows(user: str = Depends(current_user)):
    return {"cash_flows": db.cash_flows(user)}


@app.post("/api/cash-flows", status_code=201)
def add_flow(body: FlowBody, user: str = Depends(current_user)):
    return {"id": db.insert_flow(user, body.model_dump())}


@app.patch("/api/cash-flows/{flow_id}")
def patch_flow(flow_id: str, body: FlowPatch, user: str = Depends(current_user)):
    if not db.update_flow(user, flow_id, body.model_dump(exclude_unset=True)):
        raise HTTPException(404, "not found")
    return {"ok": True}


@app.delete("/api/cash-flows/{flow_id}")
def delete_flow(flow_id: str, user: str = Depends(current_user)):
    if not db.delete_flow(user, flow_id):
        raise HTTPException(404, "not found")
    return {"ok": True}


class ImportBody(BaseModel):
    source_prefix: str = Field(min_length=3, max_length=100)
    cash_flows: list[FlowBody]


@app.post("/api/cash-flows/import")
def import_flows(body: ImportBody, user: str = Depends(current_user)):
    """Idempotent: replaces previously imported flows whose source starts with source_prefix."""
    for f in body.cash_flows:
        if not (f.source or "").startswith(body.source_prefix):
            raise HTTPException(400, "every flow's source must start with source_prefix")
    n = db.replace_flows_from_source(user, body.source_prefix, [f.model_dump() for f in body.cash_flows])
    return {"imported": n}


# ---------------- FX + exports ----------------
@app.post("/api/fx/refresh")
def fx_refresh(user: str = Depends(current_user)):
    try:
        return refresh_ecb(db, FX_SINCE)
    except Exception as e:
        raise HTTPException(502, f"FX provider error: {type(e).__name__}")


bench_router = make_router(db, current_user, build_valuation, FX_SINCE)
app.include_router(bench_router)


@app.on_event("startup")
def startup_benchmarks() -> None:
    try:
        bench_router.maybe_refresh(force=True)
    except Exception as e:
        log.warning("benchmark refresh failed: %s", type(e).__name__)


@app.get("/api/export/prices.csv")
def export_prices(user: str = Depends(current_user)):
    return _csv(bench_router.store.export_rows(),
                ["provider", "symbol", "date", "close", "adj_close", "currency", "retrieved_at", "note"], "prices.csv")


@app.get("/api/export/dividends.csv")
def export_dividends(user: str = Depends(current_user)):
    return _csv(bench_router.store.export_dividends(),
                ["provider", "symbol", "ex_date", "amount", "currency", "retrieved_at", "note"], "dividends.csv")


def _csv(rows: list[dict], fields: list[str], name: str) -> StreamingResponse:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/export/cash-flows.csv")
def export_flows(user: str = Depends(current_user)):
    return _csv(db.cash_flows(user), ["date", "amount", "currency", "kind", "account_id", "transfer_group",
                                       "date_is_estimated", "source", "note"], "cash-flows.csv")


@app.get("/api/export/valuation.csv")
def export_valuation(currency: Literal["SGD", "USD"] = "SGD", fx: Literal["ecb", "ghostfolio"] = "ecb",
                     user: str = Depends(current_user)):
    v = build_valuation(user, currency, fx, dt.date.today(), None)
    rows = [{"date": d.date.isoformat(), "securities": round(d.securities, 4), "cash": round(d.cash, 4),
             "total": round(d.total, 4), "external_flow": round(d.flow, 4), "currency": currency} for d in v.days]
    return _csv(rows, ["date", "securities", "cash", "total", "external_flow", "currency"], f"valuation-{currency}.csv")


@app.get("/api/export/fx.csv")
def export_fx(user: str = Depends(current_user)):
    rows = [{"provider": "ecb", "base": "EUR", "quote": q, "date": d.isoformat(), "rate": r}
            for q, series in db.fx_rows("ecb", "EUR").items() for d, r in series]
    return _csv(rows, ["provider", "base", "quote", "date", "rate"], "fx-ecb.csv")


# ---------------- net worth ----------------
def build_net_worth(user: str, currency: str, fx_provider: str, start: Optional[dt.date], end: dt.date) -> dict:
    v = build_valuation(user, currency, fx_provider, end, None)
    acts = db.activities(user, end)
    invest_accounts = {a.account_id for a in acts if a.account_id}
    accounts = [BalanceAccount(a["id"], a["name"] or "Account", a["currency"] or currency,
                               classify(a["name"] or "", RETIREMENT_PATTERN))
                for a in db.accounts(user) if a["id"] not in invest_accounts]
    ids = {a.id for a in accounts}
    entries = [BalanceEntry(r["account_id"], r["date"], float(r["value"]))
               for r in db.account_balances(user) if r["account_id"] in ids]
    firsts = [d.date for d in v.days[:1]] + [e.date for e in entries[:1]]
    if not firsts:
        raise HTTPException(404, "no investments or balances yet")
    begin = max(start, min(firsts)) if start else min(firsts)
    if begin >= end:
        raise HTTPException(400, "start must be before end")
    fx = load_fx(db, fx_provider)
    out = net_worth(v.values(), v.flows(), accounts, entries, fx, currency, begin, end)
    out["params"] = {"start": begin.isoformat(), "end": end.isoformat(), "currency": currency, "fx": fx_provider}
    return out


@app.get("/api/networth")
def networth(start: Optional[dt.date] = None, end: Optional[dt.date] = None,
             currency: Literal["SGD", "USD"] = "SGD", fx: Literal["ecb", "ghostfolio"] = "ecb",
             user: str = Depends(current_user)):
    return build_net_worth(user, currency, fx, start, min(end or dt.date.today(), dt.date.today()))


@app.get("/api/export/networth.csv")
def export_networth(currency: Literal["SGD", "USD"] = "SGD", fx: Literal["ecb", "ghostfolio"] = "ecb",
                    user: str = Depends(current_user)):
    n = build_net_worth(user, currency, fx, None, dt.date.today())
    s = n["series"]
    rows = [{"date": d, "investments": round(s["investments"][i], 2), "cash": round(s["cash"][i], 2),
             "retirement": round(s["retirement"][i], 2), "total": round(n["total"][i], 2), "currency": currency}
            for i, d in enumerate(n["dates"])]
    return _csv(rows, ["date", "investments", "cash", "retirement", "total", "currency"], f"networth-{currency}.csv")


# ---------------- static dashboard ----------------
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
