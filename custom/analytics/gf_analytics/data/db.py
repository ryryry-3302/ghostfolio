"""Database access: read-only queries against Ghostfolio's tables + the analytics schema."""

from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path
from typing import Optional

import psycopg
from psycopg.rows import dict_row

from ..core.valuation import Activity, ExternalFlow, Split

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"
TAG_ID_DRAFT = "0c077abd-eca2-4cbb-818c-6cefbf2d169a"  # Ghostfolio's draft tag (libs/common config)


class Database:
    def __init__(self, url: str):
        self.url = url

    def connect(self):
        return psycopg.connect(self.url, row_factory=dict_row, autocommit=True)

    # ---------- migrations ----------
    def migrate(self) -> list[str]:
        applied = []
        with self.connect() as c:
            c.execute("CREATE TABLE IF NOT EXISTS analytics.schema_migrations "
                      "(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
            done = {r["version"] for r in c.execute("SELECT version FROM analytics.schema_migrations")}
            for f in sorted(MIGRATIONS.glob("*.sql")):
                if f.stem in done:
                    continue
                with c.transaction():
                    c.execute(f.read_text())
                    c.execute("INSERT INTO analytics.schema_migrations (version) VALUES (%s)", (f.stem,))
                applied.append(f.stem)
        return applied

    # ---------- Ghostfolio (read-only) ----------
    def activities(self, user_id: str, until: dt.date) -> list[Activity]:
        sql = """
            SELECT o.date, o.type::text AS type, o.quantity, o."unitPrice", o.fee, o."accountId",
                   sp."dataSource"::text AS ds, sp.symbol, sp.currency
            FROM "Order" o JOIN "SymbolProfile" sp ON sp.id = o."symbolProfileId"
            WHERE o."userId" = %s AND o.date < %s
              AND NOT EXISTS (SELECT 1 FROM "_OrderToTag" t WHERE t."A" = o.id AND t."B" = %s)
            ORDER BY o.date"""
        with self.connect() as c:
            rows = c.execute(sql, (user_id, until + dt.timedelta(days=1), TAG_ID_DRAFT)).fetchall()
        return [Activity(date=r["date"].date(), seq=r["date"].timestamp(), type=r["type"],
                         symbol=f'{r["ds"]}:{r["symbol"]}', currency=r["currency"],
                         quantity=float(r["quantity"]), unit_price=float(r["unitPrice"]),
                         fee=float(r["fee"]), account_id=r["accountId"]) for r in rows]

    def symbol_names(self, symbols: set[str]) -> dict[str, str]:
        """Readable labels; MANUAL profiles get UUID symbols in Ghostfolio, so use their name."""
        out = {}
        with self.connect() as c:
            for r in c.execute('SELECT "dataSource"::text AS ds, symbol, name FROM "SymbolProfile"'):
                key = f'{r["ds"]}:{r["symbol"]}'
                if key in symbols:
                    out[key] = r["name"] if r["ds"] == "MANUAL" and r["name"] else r["symbol"]
        return out

    def splits(self, symbols: set[str]) -> dict[str, list[Split]]:
        sql = """SELECT sp."dataSource"::text AS ds, sp.symbol, s.date, s.numerator, s.denominator
                 FROM "AssetProfileSplit" s JOIN "SymbolProfile" sp ON sp.id = s."symbolProfileId"
                 ORDER BY s.date"""
        out: dict[str, list[Split]] = {}
        with self.connect() as c:
            for r in c.execute(sql):
                key = f'{r["ds"]}:{r["symbol"]}'
                if key in symbols:
                    out.setdefault(key, []).append(Split(r["date"].date(), r["numerator"], r["denominator"]))
        return out

    def prices(self, symbols: set[str]) -> dict[str, list[tuple[dt.date, float]]]:
        out: dict[str, list[tuple[dt.date, float]]] = {}
        with self.connect() as c:
            for key in symbols:
                ds, sym = key.split(":", 1)
                rows = c.execute(
                    """SELECT date, "marketPrice" FROM "MarketData"
                       WHERE "dataSource"::text = %s AND symbol = %s ORDER BY date""",
                    (ds, sym)).fetchall()
                out[key] = [(r["date"].date(), float(r["marketPrice"])) for r in rows]
        return out

    def ghostfolio_fx(self, pairs: set[str]) -> dict[str, list[tuple[dt.date, float]]]:
        """Ghostfolio's own FX series (e.g. 'USDSGD' from Yahoo), for comparison/fallback."""
        return self.prices({f"YAHOO:{p}" for p in pairs})

    def accounts(self, user_id: str) -> list[dict]:
        with self.connect() as c:
            return c.execute('SELECT id, name, currency FROM "Account" WHERE "userId" = %s ORDER BY name',
                             (user_id,)).fetchall()

    def account_balances(self, user_id: str) -> list[dict]:
        """Ghostfolio account balance history (bank cash, CPF, ... and broker cash entries)."""
        with self.connect() as c:
            return c.execute('SELECT "accountId" AS account_id, date::date AS date, value FROM "AccountBalance" '
                             'WHERE "userId" = %s ORDER BY date', (user_id,)).fetchall()

    # ---------- external cash flows ----------
    def cash_flows(self, user_id: str) -> list[dict]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM analytics.external_cash_flow WHERE user_id = %s ORDER BY date, created_at",
                             (user_id,)).fetchall()
        for r in rows:
            r["id"], r["amount"] = str(r["id"]), float(r["amount"])
            r["transfer_group"] = str(r["transfer_group"]) if r["transfer_group"] else None
        return rows

    def flows_for_engine(self, user_id: str) -> list[ExternalFlow]:
        return [ExternalFlow(r["date"], r["amount"], r["currency"].strip(), r["kind"], r["account_id"],
                             r["date_is_estimated"]) for r in self.cash_flows(user_id)]

    FLOW_FIELDS = ("account_id", "date", "amount", "currency", "kind", "transfer_group",
                   "date_is_estimated", "source", "note")

    def insert_flow(self, user_id: str, f: dict) -> str:
        vals = [f.get(k) for k in self.FLOW_FIELDS]
        with self.connect() as c:
            r = c.execute(f"""INSERT INTO analytics.external_cash_flow (user_id, {", ".join(self.FLOW_FIELDS)})
                              VALUES (%s, {", ".join(["%s"] * len(vals))}) RETURNING id""",
                          [user_id, *vals]).fetchone()
        return str(r["id"])

    def update_flow(self, user_id: str, flow_id: str, f: dict) -> bool:
        sets = [k for k in self.FLOW_FIELDS if k in f]
        if not sets:
            return False
        with self.connect() as c:
            cur = c.execute(f"""UPDATE analytics.external_cash_flow SET {", ".join(f"{k} = %s" for k in sets)},
                                updated_at = now() WHERE id = %s AND user_id = %s""",
                            [f[k] for k in sets] + [flow_id, user_id])
            return cur.rowcount == 1

    def delete_flow(self, user_id: str, flow_id: str) -> bool:
        with self.connect() as c:
            return c.execute("DELETE FROM analytics.external_cash_flow WHERE id = %s AND user_id = %s",
                             (flow_id, user_id)).rowcount == 1

    def replace_flows_from_source(self, user_id: str, source_prefix: str, flows: list[dict]) -> int:
        """Atomically replace all flows whose source starts with `source_prefix` (idempotent re-import)."""
        with self.connect() as c, c.transaction():
            c.execute("DELETE FROM analytics.external_cash_flow WHERE user_id = %s AND source LIKE %s",
                      (user_id, source_prefix + "%"))
            for f in flows:
                vals = [f.get(k) for k in self.FLOW_FIELDS]
                c.execute(f"""INSERT INTO analytics.external_cash_flow (user_id, {", ".join(self.FLOW_FIELDS)})
                              VALUES (%s, {", ".join(["%s"] * len(vals))})""", [user_id, *vals])
        return len(flows)

    # ---------- FX cache ----------
    def fx_rows(self, provider: str, base: str) -> dict[str, list[tuple[dt.date, float]]]:
        out: dict[str, list[tuple[dt.date, float]]] = {}
        with self.connect() as c:
            for r in c.execute("SELECT quote, date, rate FROM analytics.fx_observation "
                               "WHERE provider = %s AND base = %s ORDER BY date", (provider, base)):
                out.setdefault(r["quote"].strip(), []).append((r["date"], float(r["rate"])))
        return out

    def fx_last_date(self, provider: str, base: str) -> Optional[dt.date]:
        with self.connect() as c:
            r = c.execute("SELECT max(date) AS d FROM analytics.fx_observation WHERE provider = %s AND base = %s",
                          (provider, base)).fetchone()
        return r["d"]

    def upsert_fx(self, provider: str, base: str, rows: list[tuple[str, dt.date, float]]) -> int:
        with self.connect() as c, c.transaction():
            with c.cursor() as cur:
                cur.executemany(
                    """INSERT INTO analytics.fx_observation (provider, base, quote, date, rate)
                       VALUES (%s, %s, %s, %s, %s)
                       ON CONFLICT (provider, base, quote, date) DO UPDATE
                         SET rate = EXCLUDED.rate, retrieved_at = now()
                         WHERE NOT analytics.fx_observation.is_manual""",
                    [(provider, base, q, d, r) for q, d, r in rows])
        return len(rows)


def new_uuid() -> str:
    return str(uuid.uuid4())
