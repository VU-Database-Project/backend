# SQL Explorer API

Flask API for the SQL Explorer frontend. It uses local SQLite by default and can use
PostgreSQL, including Supabase PostgreSQL, when `DATABASE_URL` is configured.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate                 # Windows: .venv\\Scripts\\activate
python -m pip install -r requirements.txt
export FRONTEND_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
python app.py
```

The app listens on `127.0.0.1:5000` by default. Without `DATABASE_URL`, the synthetic
dataset is stored at `database/learning.db` (override with `DATABASE_PATH`). With
`DATABASE_URL`, the backend connects to PostgreSQL using `psycopg2` and sets
`search_path` to `public`.

Get the PostgreSQL connection string from the Supabase project's **Connect** dialog and
provide it as a server-side environment variable. `.env.example` lists variable names
for reference; this app does not load `.env` files automatically.

On PostgreSQL startup, missing learning tables and the `honorstudents` view are created
with `IF NOT EXISTS` / `CREATE OR REPLACE VIEW`. Seed rows use `ON CONFLICT DO NOTHING`.
Existing tables are not dropped or replaced; a conflicting schema causes startup to fail.
The `/api/reset` endpoint is disabled for PostgreSQL.

## Frontend API

- `GET /api/topics`
- `GET /api/topics/:slug`
- `GET /api/health/db` (PostgreSQL-only; read-only `SELECT 1` and student count)
- `GET /api/datasets`
- `GET /api/datasets/:id/schema`
- `POST /api/query/analyze`
- `POST /api/query/evaluate`

The database health endpoint returns an error when `DATABASE_URL` is not configured
and never falls back to SQLite. Its response does not include connection credentials.

The request shape for analysis/evaluation is `{ "query": "...", "dialect": "mysql" | "tsql", "datasetId": "university-demo-v1" }`. Responses and feature mapping are documented in the frontend repository's `docs/API_INTEGRATION_AUDIT.md`.

## Safety model

Read-only queries use a PostgreSQL read-only transaction and a one-second statement
timeout, or SQLite's authorizer/query-only mode locally. Results are limited to 500 rows.
Successful mutation statements executed through the playground are persisted. The API
does not currently authenticate users; do not expose it publicly with a privileged
database account.

MySQL and T-SQL are curriculum-focused compatibility layers over PostgreSQL or SQLite,
not live MySQL or SQL Server services.

## Tests

```bash
python -m unittest discover -s tests -v
```
