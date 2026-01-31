# Tess McGill Backend

This project provides a deployable FastAPI backend for Tess McGill, with export endpoints, provenance metadata, and consent-scoped access controls.

## Features
- Modular export endpoints (public, consent-scoped, push)
- Multiple data formats: Parquet, CSV, GeoJSON, NDJSON
- Provenance metadata and audit-friendly exports
- Consent-scoped access controls (stub)
- Feedback and push registration endpoints (stub)
- Deployable via Docker or direct Uvicorn

## Quickstart
1. Clone/download this repository
2. Install dependencies (see below)
3. Run the backend server
4. Access API endpoints for data export

## Requirements
- Python 3.10+
- pip

## Setup
```bash
pip install -r requirements.txt
uvicorn main:app --reload
```

## Configuration
Environment variables:
- `APP_NAME` (default: `Tess McGill`)
- `APP_VERSION` (default: `1.0.0`)
- `APP_API_KEYS` (comma-separated API keys for general access)
- `ORG_API_KEYS` (comma-separated `org_id:key` pairs for tenant access)
- `MAX_PAGE_SIZE` (default: `1000`)
- `ADMIN_API_KEY` (admin key for reload endpoint)
- `DATA_DIR` (directory containing the Tess McGill Excel files)
- `TRACKER_FILE` (default: `TESS_McGill_Tracker_v3.xlsx`)
- `TRACKER_EXPANDED_FILE` (default: `TESS_McGill_Tracker_v3_EXPANDED.xlsx`)
- `BACKTEST_VALIDATION_FILE` (default: `TESS_McGill_Backtest_Validation.xlsx`)
- `BACKTEST_100_FILE` (default: `TESS_McGill_100_Case_Backtest.xlsx`)
- `SIGNING_SECRET` (HMAC secret for export manifests)
- `AUDIT_LOG_PATH` (JSONL audit log path)
- `LICENSE_LIMITS` (comma-separated `api_key:limit` pairs)
- `LICENSE_WINDOW` (default: `month`, supports `day`, `week`, `month`)
- `DB_PATH` (SQLite database path for usage + audit logs)
- `LANDING_PATH` (HTML landing page path)

Example:
```bash
APP_API_KEYS=public-key-1,public-key-2
ORG_API_KEYS=acme:acme-key,globex:globex-key
ADMIN_API_KEY=admin-key-1
DATA_DIR=/path/to/tess-data
SIGNING_SECRET=super-secret
AUDIT_LOG_PATH=/var/log/tess/audit.log
LICENSE_LIMITS=public-key-1:100000,acme-key:50000
LICENSE_WINDOW=month
DB_PATH=/path/to/tess.db
LANDING_PATH=/path/to/landing/index.html
```

All export endpoints require `x-api-key` when keys are configured.

## Docker
```bash
docker build -t tess-mcgill .
docker run -p 8000:8000 --env-file .env tess-mcgill
```

## Deploy (Railway / Render / Vercel)
Recommended: Railway or Render using the Dockerfile.

**Railway**
1. Create a new project from GitHub
2. Railway auto-detects `Dockerfile` or `railway.toml`
3. Set env vars in the Railway dashboard

**Render**
1. Create a new Web Service from GitHub
2. Select Docker environment
3. Render uses `render.yaml` or the `Dockerfile`

**Vercel**
For Vercel, deploy as a container or use a separate static landing page repo.

## API Endpoints
- `GET /exports/public/cases`
- `GET /exports/public/signals`
- `GET /exports/public/aggregates`
- `GET /exports/consent/{org_id}/cases`
- `GET /exports/consent/{org_id}/signals`
- `POST /exports/push/register`
- `POST /exports/feedback`
- `GET /health`
- `GET /engine/status`
- `GET /engine/weights`
- `POST /engine/score`
- `GET /engine/predictions/active`
- `GET /engine/predictions/master`
- `GET /engine/scorecard`
- `GET /engine/sector-dashboard`
- `GET /engine/catalyst-calendar`
- `GET /engine/backtest/summary`
- `GET /engine/backtest/detailed`
- `GET /engine/backtest/full`
- `GET /engine/backtest/predictive-power`
- `GET /engine/validation-report`
- `GET /engine/benchmark`
- `POST /engine/verify-manifest`
- `GET /engine/metrics/timeseries`
- `GET /` (landing page)
- `POST /admin/reload`
- `GET /admin/usage`
- `POST /admin/usage/reset`
- `GET /admin/audit/search`
- `GET /reports/tenant/summary`
- `GET /reports/tenant/exports`

See protocol documentation for details.

## License
Proprietary. See `LICENSE`.
