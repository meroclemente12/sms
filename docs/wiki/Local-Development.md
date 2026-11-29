# Local development

## Option A: everything in Docker (easiest)

Needs only [Docker Desktop](https://www.docker.com/products/docker-desktop/).

```bash
docker compose up --build
```

`docker-compose.yml` starts three services:

| Service | Image | Port | Notes |
| --- | --- | --- | --- |
| `db` | `postgres:16` | 5432 | user/password/db `banahaw`; data in the `pgdata` volume |
| `api` | `backend/Dockerfile` | 8000 | runs migrations, then `seed-demo` because `SEED_DEMO=true` |
| `web` | `frontend/Dockerfile` | 8080 | Vite build served by nginx, built with `VITE_API_URL=http://localhost:8000` |

When the log says `Uvicorn running`, open <http://localhost:8080>. Interactive API docs
(Swagger) are at <http://localhost:8000/docs>.

Demo sign-ins (spa code `banahaw`, password `banahaw-demo`):

| Email | Role |
| --- | --- |
| `owner@banahaw.ph` | Admin |
| `manager@banahaw.ph` | Manager |
| `desk@banahaw.ph` | Front desk |
| `accounts@banahaw.ph` | Accountant |

The demo spa (`backend/app/demo.py`) has one branch (Main) with four single rooms, a
couples suite and a foot spa lounge, a sample menu, six therapists with shifts for the
next two weeks, and a few bookings today and tomorrow.

Everyday commands:

- Stop: `Ctrl+C`, or `docker compose down` if started with `-d`.
- Empty the database and start over: `docker compose down -v`, then `up --build`.
- After pulling new code: `docker compose up --build` (data is kept; new migrations run).
- Port clash on 5432, 8000 or 8080: change the left-hand number under `ports:`. For
  8000 also change `VITE_API_URL` (web build arg) and `CORS_ORIGINS` (api).

The Docker secrets are public. Never put real client data in this setup.

### How the API container starts

`backend/docker-entrypoint.sh`:

1. `alembic upgrade head`
2. `python -m app.cli seed-demo` if `SEED_DEMO=true`
3. `uvicorn app.api.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers`

The image is `python:3.12-slim` with dependencies installed by `uv sync --frozen
--no-dev` into `/opt/venv`, running as an unprivileged `api` user (uid 10001).

## Option B: run backend and frontend directly (for coding)

Requirements: Python 3.12 with [uv](https://docs.astral.sh/uv/), Node 22 (see
`frontend/.nvmrc`), Docker for the database.

```bash
# Database only
docker compose up -d db

# Backend
cd backend
uv sync
export DATABASE_URL=postgresql+psycopg://banahaw:banahaw@localhost:5432/banahaw
uv run alembic upgrade head
uv run python -m app.cli seed-demo          # or create-tenant, see CLI page
uv run uvicorn app.api.main:app --reload    # http://localhost:8000/docs

# Frontend (second terminal)
cd frontend
npm install
npm run dev                                 # http://localhost:5173
```

The frontend defaults to `http://localhost:8000` for the API and the API's default
`CORS_ORIGINS` is `http://localhost:5173`, so no extra settings are needed. A
`backend/.env` file is also read (see [[Configuration]]).

## Lint and format

```bash
cd backend && uv run ruff check . && uv run ruff format --check .
cd frontend && npx eslint . && npm run build     # build also type-checks (tsc -b)
```

CI runs exactly these; see [[Testing and CI]].
