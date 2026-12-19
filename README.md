# Cashflow — Self-Hosted US/JP Data Layer

Self-hosted multi-currency (`USD` + `JPY`) financial aggregation backend built for TrueNAS via Docker Compose.

## Services

- **`db`** (`postgres:18-alpine`): Unified ledger (`institutions`, `accounts`, `balance_snapshots`, `statements`, `transactions`, `categories`, `category_rules`, `transaction_category_overrides`, `fx_rates`, `sync_runs`, `connector_state`).
- **`api`** (Python 3.15 / FastAPI + React PWA): Ingestion engine, SimpleFIN Protocol v2 poller (US), Frankfurter ECB daily FX poller, authoritative PDF/CSV statement parser & reconciliation engine (`poppler-utils`), cross-account transfer/CC-payment pairing, APScheduler cron jobs, embedded Streamable HTTP MCP server (`/mcp`), REST API (`/docs`), and mobile PWA frontend.
- **`mf-collector`** (Playwright 1.66 / Chromium): Isolated Chromium worker for Money Forward ME (Free tier) with persisted session cookies (`storageState.json`).

## Quick Start

### Local Development (build from source)
```bash
cp .env.example .env
# Edit DATA_DIR, POSTGRES_PASSWORD, and APP_PASSWORD
docker compose up -d --build
```

### TrueNAS (prebuilt GHCR images)
Pushes to `main` automatically publish `ghcr.io/kalutes/cashflow-api:latest` and `ghcr.io/kalutes/cashflow-mf-collector:latest` via `.github/workflows/docker-publish.yml`. Deploy [`docker-compose.truenas.yml`](docker-compose.truenas.yml) directly in TrueNAS Apps ("Install via YAML") or Dockge with your dataset path (`DATA_DIR`) and `APP_PASSWORD`.

Open the web UI on your LAN at `http://<truenas-ip>:8000` (Swagger UI at `/docs`).

## Password Protection & MCP Access

Set `APP_PASSWORD` in `.env` to protect both the web UI / REST API (`/api/*`, `/docs`) and the embedded Streamable HTTP MCP server (`/mcp`) with a single shared password (leave unset/empty to disable auth in local development):

- **Web UI**: prompts for `APP_PASSWORD` on first load and stores an `HttpOnly` 30-day signed session cookie. Changing `APP_PASSWORD` immediately invalidates existing sessions.
- **`curl` / API clients**: pass `-H "Authorization: Bearer $APP_PASSWORD"`.
- **MCP client config** (Streamable HTTP):
  ```json
  {
    "mcpServers": {
      "cashflow": {
        "url": "http://<truenas-ip>:8000/mcp",
        "headers": {
          "Authorization": "Bearer <APP_PASSWORD>"
        }
      }
    }
  }
  ```

## Connecting Data Sources

### 1. FX Rates (USD/JPY)
Backfill historical daily ECB rates (from 2024-01-01):
```bash
curl -X POST http://localhost:8000/api/sync/fx
```

### 2. US Accounts via SimpleFIN Bridge (Capital One, First Tech FCU)
1. Link Capital One and First Tech FCU in SimpleFIN Bridge and generate a one-time Setup Token.
2. Claim and persist the Access URL:
```bash
curl -X POST http://localhost:8000/api/sync/simplefin/claim \
  -H "Content-Type: application/json" \
  -d '{"setup_token": "<BASE64_SETUP_TOKEN>"}'
```
3. Run an initial 90-day backfill sync:
```bash
curl -X POST http://localhost:8000/api/sync/simplefin \
  -H "Content-Type: application/json" \
  -d '{"lookback_days": 90, "include_pending": true}'
```

### 3. Japan Accounts via Money Forward ME (MUFG Bank, MUFG Card, Rakuten Card, PayPay Card)
1. Link all 4 institutions in Money Forward ME (fits within the Free tier's 4-institution limit).
2. Log into `https://moneyforward.com` in your desktop browser, export cookies as JSON (e.g., via Cookie-Editor), and paste them into the **Statements → Money Forward** session box in the web UI (or `POST /api/sync/moneyforward/session`).
3. Trigger a scrape (Pass 1 refresh + Pass 2 scrape run automatically daily at `05:30` and `06:00 JST`):
```bash
curl -X POST http://localhost:8000/api/sync/moneyforward \
  -H "Content-Type: application/json" \
  -d '{"months_back": 2, "trigger_refresh": false}'
```

### 4. Authoritative Statement Upload & Reconciliation (PDF / Official CSV)
Bulk-upload official PDFs and CSVs via the **Statements** tab in the web UI (or `POST /api/statements/import`). Auto-detects Capital One Venture X/VentureOne PDF, First Tech Checking+Savings PDF, JP Post Bank CSV, MUFG Bank CSV, MUFG Card CSV, and Rakuten Card CSV. Matching provisional aggregator transactions are promoted to `verified`, leftover provisional rows in closed periods are marked `superseded`, and source files are archived under `${DATA_DIR}/statements/`.
