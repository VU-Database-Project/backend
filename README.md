# SQL Explorer API

Flask API for the SQL Explorer frontend. PostgreSQL is the only supported database;
the service requires `DATABASE_URL` and never falls back to SQLite or JSON data.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate                 # Windows: .venv\\Scripts\\activate
python -m pip install -r requirements.txt
export FRONTEND_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
python app.py
```

The app listens on `127.0.0.1:5000` by default. Configure `DATABASE_URL` with the
PostgreSQL URI from the Supabase project's **Connect** dialog. Connections use
`sslmode=require`, a five-second connect timeout, and the `public` schema.

`.env.example` lists variable names only; it contains no credentials and is not loaded
automatically. Configure `DATABASE_URL` as a secret environment variable in Render.

Startup creates missing tables, indexes, constraints, and the `honorstudents` view
without dropping or replacing existing relations. It applies only additive migrations
for nullable `course.prerequisitecourseid` and `enrollment.grade` columns. Seed records
use `ON CONFLICT DO NOTHING`; existing records are never overwritten. Incompatible
columns, case-variant relation names, or invalid existing data stop startup with an
explicit error so they can be migrated manually. `/api/reset` is disabled.

The `curriculum.json` file supplies lesson text and examples only; it is not used as a
database or query-result fallback.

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
timeout. Results are limited to 500 rows.
Successful mutation statements executed through the playground are persisted. The API
does not currently authenticate users; do not expose it publicly with a privileged
database account.

MySQL and T-SQL are curriculum-focused compatibility layers over PostgreSQL, not live
MySQL or SQL Server services.

## Tests

```bash
python -m unittest discover -s tests -v
```

Database-backed tests require `TEST_DATABASE_URL` to point to a dedicated PostgreSQL
test database, never the production database. CRUD integration tests roll back their
unique test record.
