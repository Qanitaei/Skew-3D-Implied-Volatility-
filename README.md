# Skew-3D-Implied-Volatility

Cloudflare Worker + KV API for 3D implied-volatility surfaces and near-ATM mispricing research.

**Live worker:** https://skew-3d-implied-volatility-shiny-darkness-9ebb.2s6m8rz8fc.workers.dev/

**Matrix display:** https://skew-3d-implied-volatility-shiny-darkness-9ebb.2s6m8rz8fc.workers.dev/display

**OpenAPI 3.0.3:** https://skew-3d-implied-volatility-shiny-darkness-9ebb.2s6m8rz8fc.workers.dev/openapi.json

| Binding | Backend | Resource |
|---------|---------|----------|
| `SKEW_IV` | KV | `Skew-3D-Implied-Volatility` (`6090feecea284af3a313401f8d0ef0a9`) |
| `ALPACA_MATRIX` | R2 | `alpaca-options-matrix-backup` |

## Endpoints

| Path | Description |
|------|-------------|
| `GET /display` | Overpriced / underpriced expiration × strike matrix UI |
| `GET /openapi.json` | OpenAPI 3.0.3 spec |
| `GET /health` | Worker + KV/R2 health |
| `GET /dates` | Available as-of dates (historical + latest) |
| `GET /tickers` | Global manifest + matrix symbols |
| `GET /v1/as_of/{date\|latest}` | Day summary |
| `GET /v1/as_of/{date}/matrix/{symbol}` | Live matrix from latest Alpaca R2 pull |
| `GET /v1/as_of/{date}/surface/{symbol}` | DTE × moneyness IV grid |
| `GET /v1/as_of/{date}/overpriced` | Mark ≫ HV Black-Scholes |
| `GET /v1/as_of/{date}/underpriced` | Mark ≪ HV Black-Scholes |
| `GET /v1/as_of/{date}/ticker-bias` | Ticker mean-edge rankings |

## Sync latest Alpaca pull

```bash
cp .env.example .env   # fill CLOUDFLARE_* credentials
npm install
npm run pull           # read latest by-date manifest from R2 alpaca-options-matrix-backup
npm run upload -- --skip-matrices  # append rankings/surfaces/hv map; keep prior as_of history
npm run deploy         # bind SKEW_IV (KV) + ALPACA_MATRIX (R2) and publish worker
```

Uploads are append-only for derived skew data: each day writes `as_of/{date}/*` and the
global `manifest` **merges** prior dates instead of replacing them.

`GET /v1/as_of/latest/matrix/{symbol}` prefers a live read of
`{SYMBOL}/options_matrix/{YYYY-MM-DD}` from R2 `alpaca-options-matrix-backup`, so the
display stays current with the most recent options matrix pull.

## Data

- Source matrices (R2): `{TICKER}/options_matrix/{YYYY-MM-DD}` + `by-date/{YYYY-MM-DD}/manifest`
- Derived payload: `data/iv_surface_payload.json`
- Optional matrix cache files: `data/matrices/{as_of}/{SYMBOL}.json` (gitignored)

Pricing: edge = `(mark − BS) / BS` where BS is Black-Scholes-Merton using close-to-close HV
(`r=4%`, `T=dte/365.25`). When the latest Alpaca export omits `bs_price`/HV, the pull script and
live matrix API enrich from the newest prior HV map / enriched export (fallback: OHLCV 252d HV).

Filter: DTE 5–180, moneyness 0.90–1.10, mark & BS ≥ $0.50, OI ≥ 20 or volume ≥ 10, mark/BS in [0.25, 4].
Latest integrated pull: **2026-12-31** (100 tickers sourced; 70 with eligible rows; 18233 eligible). Historical SKEW_IV `as_of` dates retained (92 total through 2026-12-31; prior days including 2026-12-30 intact).

2027-01-01 cron: R2 had a `by-date/2027-01-01/manifest` (100 tickers) but sample matrices had null marks (New Year’s Day holiday), so the pull skipped that export and refreshed the last usable as-of **2026-12-31** without overwriting earlier skew history.

