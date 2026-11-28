# gf-analytics

Analytics sidecar for this Ghostfolio fork: money-weighted (XIRR) and time-weighted (TWR)
returns based on real external cash flows, with a small dashboard. Runs as its own service
next to the stock Ghostfolio image, so upstream upgrades never conflict with it.

## Architecture
```
browser ──► gateway :3333 ─┬─ /analytics/* ─► gf-analytics app (in-process)
                           └─ everything else ─► Ghostfolio 127.0.0.1:3335 (reverse proxy,
                                                 + "Analytics" tab script injected into its HTML)
gf-analytics app
                │
                └─► Postgres as role gf_analytics
                      public.*     read-only: Order, SymbolProfile, MarketData, AssetProfileSplit, Account, AccountBalance, _OrderToTag
                      analytics.*  owned: external_cash_flow, fx_observation, schema_migrations
```
- `gf_analytics/core/`: pure, dependency-free calculations (unit-tested)
  - `valuation.py`: daily value = positions (split-adjusted) x last close x FX + reconstructed cash
  - `xirr.py`: XIRR (bracketed bisection, Actual/365)
  - `twr.py`: daily chain-linked TWR, flows at start of day
  - `performance.py`: arbitrary-period metrics, calendar year/month breakdown
- `gf_analytics/data/`: SQL access + FX providers (`ecb` via Frankfurter, cached; `ghostfolio` = Yahoo series)
- `gf_analytics/api/`: FastAPI app + static dashboard (Chart.js vendored, strict CSP); `gateway.py` is the
  single-port entry point. Auth: Ghostfolio's own JWT (`Authorization: Bearer`, read from Ghostfolio's
  browser storage on the shared origin) or the `gfa_session` cookie; both verified with `JWT_SECRET_KEY`

## Definitions
| Metric | Definition |
|---|---|
| External flow | Deposit / withdrawal into the brokerage accounts (table `analytics.external_cash_flow`). Dividends, sale proceeds and reinvestment are internal. Transfers between accounts count only in account-level views |
| Value | Securities at closing prices + reconstructed cash (deposits − buys − fees + sells + dividends, converted at each day's FX) |
| XIRR | Annualized IRR of −flows and +ending value (+ −opening value for sub-periods) |
| TWR | Π(1 + r_t) − 1 with r_t = V_t / (V_{t−1} + F_t) − 1; annualized only for periods ≥ 1 year |

## Benchmarks (Phase 5)
Six benchmarks are seeded in `analytics.benchmark` (SWRD.L, VOO, QQQ, ES3.SI, VWRA.L, VT) with their
trading currency and dividend withholding rate (30% for US-domiciled funds, 0 otherwise).
- Market data: Yahoo chart endpoint (unofficial) → cached in `analytics.price_observation`,
  `dividend_event`, `split_event` with source and retrieval time; refreshed incrementally at
  startup and at most every 6 hours; never deleted. Rows with provider `manual`
  (`POST /api/benchmarks/{id}/prices`) override provider rows.
- **Method A (time-weighted):** total-return index in the reporting currency from split-adjusted
  closes + dividends × (1 − withholding), reinvested at the ex-date close.
- **Method B (same deposits):** each external flow is invested in the benchmark on the next
  trading day (FX at the deposit date), optional fees / whole shares / dividend policy; results go
  through the same XIRR/TWR code as the real portfolio. For a sub-period, the benchmark starts
  with the real portfolio's value at the start date.
- **No double counting:** dividend-adjusted closes are never used in calculations; they serve
  only as a check that closes + dividends reproduce the provider's total return (warning if
  they differ by > 0.5%). Other checks: stale/missing data, gaps, > 15% daily moves, dividends in
  accumulating funds, price scale vs Ghostfolio's own prices (GBp/GBP).
- Stooq was not added as an automatic fallback: since 2026 its CSV download needs a CAPTCHA-issued
  API key with an unpublished quota. Use the manual price import instead.

## Actual broker cash
Reconstructed cash drifts from reality (broker FX spreads, unrecorded fees, estimated dividends). When
every account that holds trades has a Ghostfolio cash balance, the consolidated valuation uses the actual
balances from that date: cash = reconstructed + (actual − reconstructed on the observation date) until the
next observation. Earlier days are unchanged, so the accumulated drift appears once on the first
observation date (`core/reconcile.py`). The Data quality panel reports the difference.

## Net worth
`GET /api/networth` (+ `/api/export/networth.csv`): investments (the valuation above) + accounts that have
balance history but no activities (bank cash, CPF, 401k), entered in Ghostfolio (Accounts → Cash Balances).
Balances carry forward until the next entry and are converted at each day's FX rate. Accounts holding
activities are excluded from the balance side (their cash is reconstructed). Names matching
`NETWORTH_RETIREMENT_PATTERN` (default: cpf, psea, 401k, ira, srs, pension, retirement) count as retirement.
The period change is split into investment gains (value change − external flows) and savings/other; no
return % is shown for net worth. Balances older than 45 days are flagged.

## Known limitations (reported in the dashboard's "Data quality" panel)
- Deposit dates from the legacy workbook are estimates (1st of the month) until edited.
- Cash is held in the reporting currency; FX moves on idle foreign cash are ignored.
- Assets without provider prices (delisted, MANUAL) are valued at the last traded price.
- ECB publishes one reference rate per business day (14:15 CET), not market-close rates.

## Development
```bash
pip3 install --target .deps --no-deps -r requirements.lock
python3 -m unittest discover -s tests -t .         # core tests, no deps needed
```

## Deployment
Manifests: `~/k8s-manifests/finance/gf-analytics.yaml`, `analytics-db-setup-job.yaml`.
```bash
custom/analytics/deploy.sh            # deploys committed HEAD, restarts the pod
```
Endpoints (all under `/analytics` behind the gateway): `/` dashboard, `/api/performance?start=&end=&currency=SGD|USD&fx=ecb|ghostfolio&account=`,
`/api/cash-flows` (CRUD, `/import`), `/api/benchmarks?…&fee_fixed=&fee_pct=&fractional=&dividends=reinvest|cash&ids=`,
`/api/benchmarks/meta`, `/api/benchmarks/refresh`, `/api/export/{cash-flows,valuation,fx,prices,dividends}.csv`, `/api/fx/refresh`.
