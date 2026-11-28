# Custom extensions (personal fork)

Everything specific to this fork lives under `custom/` so upstream merges stay conflict-free.
Any change outside this directory must be listed below.

| Path | Purpose |
|---|---|
| `custom/importer/` | One-off / repeatable migration from the legacy Google Sheets workbooks (Python, not part of the build) |
| `custom/analytics/` | gf-analytics sidecar: XIRR / TWR on real cash flows + dashboard (separate service; also the single-port gateway on :3333 that proxies Ghostfolio and adds an Analytics tab; reads Ghostfolio's DB read-only) |

## Changes outside `custom/`
None yet.

## Upstream sync
`main` is based on upstream release tags (currently `3.100.0`, matching the deployed image).
To upgrade: `git fetch upstream --tags && git merge <new-tag>`, then bump the image tag in
`~/k8s-manifests/finance/ghostfolio.yaml`.
