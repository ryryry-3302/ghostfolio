# Legacy spreadsheet importer

Migrates an InvestmentMoats-style "Stock Portfolio Tracker" workbook plus a monthly
financial-goals workbook into Ghostfolio, and writes portable, application-independent CSVs.

Python 3 stdlib + `openpyxl` (installed locally, not committed):

```bash
pip3 install --target .deps openpyxl
```

Personal configuration and outputs live **outside this repository** (the config path is
passed on the command line; relative paths inside it resolve against the config's folder).
See `import-config.example.json` for the schema.

## Pipeline

| Step | Command | Writes / does |
|---|---|---|
| extract | `python3 -m gf_import.cli --config CFG extract` | `normalized/transactions.csv`, `cash_flows.csv` (deposits), `valuations_daily.csv`, `valuations_monthly.csv`, `sheet_holdings.csv` |
| build | `... build` | `out/ghostfolio-import-stage1.json`, `build-issues.json`, `holdings-vs-sheet.json` (units + average cost vs the sheet's Stock Summary) |
| load | `... load` (dry run) / `... load --apply` | sets base currency, imports via `POST /api/v1/import` (dry run first, aborts on any error), creates configured splits. Refuses to import twice into the same account unless `--force` |
| dividends | `... dividends` / `... dividends --apply` | merges provider ex-date dividends with recorded ones; unmatched events become estimated net dividends (tag "Estimated dividend"). Needs Ghostfolio's market data gathering to have finished |
| validate | `... validate` | quantities vs expected; Ghostfolio daily value vs the sheet's daily SGD snapshots and month-end values (`out/validation-report.json`) |

## Rules applied
- Only user-entered columns are read; all derived columns are recomputed.
- Rows are re-sorted by date; same-day order follows the sheet and is encoded as seconds
  (Ghostfolio breaks same-timestamp ties randomly).
- Splits come from config, dated per the market-data provider (Ghostfolio adjusts activities
  before the split date; provider prices are adjusted at the real split date). Sheet "Split"
  rows are ignored and reported.
- Recorded dividends keep their cash amount; quantity = position held.
- Delisted securities use a `MANUAL` asset profile; the symbol must start with `GF_`.
- Every activity's comment names its source sheet and row; tags mark import provenance,
  promotional (zero-cost) shares, corrections and estimates.
- Deposits are **not** imported into Ghostfolio (it has no deposit activity type); they are
  kept in `cash_flows.csv` for the custom analytics module.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```
