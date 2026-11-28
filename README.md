# SQL Explorer API (experimental backend)

Flask API and a local SQLite seed database for the experimental `Emon-lite/sql-explorer_test1` frontend. This backend is not the original production backend and is not deployed by this integration work.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate                 # Windows: .venv\\Scripts\\activate
python -m pip install -r requirements.txt
export FRONTEND_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
python app.py
```

The app listens on `127.0.0.1:5000` by default and stores the synthetic dataset at `database/learning.db` (override with `DATABASE_PATH`). For a local Vite preview that needs an externally reachable API process, use `HOST=0.0.0.0` and a development-only port. Set `FRONTEND_ORIGINS` explicitly if the browser calls this backend directly; the Vite proxy avoids browser CORS in the standard local setup.

`.env.example` lists environment-variable names for reference only. Export them in the shell or configure them in the process manager; this app does not load `.env` files automatically.

## Frontend API

- `GET /api/topics`
- `GET /api/topics/:slug`
- `GET /api/datasets`
- `GET /api/datasets/:id/schema`
- `POST /api/query/analyze`
- `POST /api/query/evaluate`

The request shape for analysis/evaluation is `{ "query": "...", "dialect": "mysql" | "tsql", "datasetId": "university-demo-v1" }`. Responses and feature mapping are documented in the frontend repository's `docs/API_INTEGRATION_AUDIT.md`.

## Safety model

The shared sample data is read-only over HTTP. Query evaluation allows a bounded, single read-only statement over the six whitelisted sample relations, uses an SQLite authorizer and `query_only`, applies a one-second execution budget, and returns at most 500 rows. The legacy confirmation/reset routes cannot enable writes. `reset_database()` is an internal development/test helper and is not exposed as a mutating API.

The MySQL and T-SQL dialects are a curriculum-focused compatibility layer over SQLite; this is not a live MySQL or SQL Server service.

## Tests

```bash
python -m unittest discover -s tests -v
```
