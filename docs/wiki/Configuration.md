# Configuration

The API reads its settings from environment variables (or `backend/.env`) through
`app/config.py` (Pydantic Settings). Names are case-insensitive.

| Variable | Default | What it does |
| --- | --- | --- |
| `ENVIRONMENT` | `development` | `production` turns on safety checks: the API refuses to start unless `JWT_SECRET` is set to a non-default value of 32+ characters |
| `DATABASE_URL` | `postgresql+psycopg://banahaw:banahaw@localhost:5432/banahaw` | PostgreSQL connection. `postgres://` and `postgresql://` URLs (as Neon and Render show them) are rewritten to the psycopg 3 driver automatically |
| `OWNER_DATABASE_URL` | empty (same as `DATABASE_URL`) | The database owner, for migrations and the CLI only. In production `DATABASE_URL` is the limited `banahaw_app` login |
| `JWT_SECRET` | insecure dev value | HMAC key for sign-in tokens (HS256). Changing it signs everyone out |
| `ACCESS_TOKEN_HOURS` | `12` | Token lifetime |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated browser origins allowed to call the API |
| `SLOT_STEP_MIN` | `15` | Minutes between start times offered by the free-time search |
| `SEED_DEMO` | `false` (entrypoint) | `true` loads the demo spa at container start. Docker Compose sets it to `true`; production must keep `false` |
| `DEMO_PASSWORD` | `banahaw-demo` | Password for the demo users created by `seed-demo` |
| `ADMIN_PASSWORD` | (prompted) | Lets `create-tenant` run without an interactive prompt |
| `PORT` | `8000` | Port uvicorn listens on in the container (Render sets it) |
| `STORAGE_BACKEND` | `auto` | Where attached photos go: `r2`, `local` (a folder on the API server, development only), `off`. `auto` picks `r2` when `R2_BUCKET` is set, else `local`, except in production where it is `off`. Production refuses `local` |
| `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` | (empty) | Cloudflare R2 bucket and API token for attachments. All four are needed for `r2` |
| `LOCAL_STORAGE_DIR` | `./uploads` | Folder for `local` storage |
| `PUBLIC_API_URL` | `http://localhost:8000` | Address the browser uses to reach the API, for `local` upload and view links |
| `TEST_DATABASE_URL` | `postgresql+psycopg://postgres@localhost:5433/banahaw_test` | Database the tests drop and recreate |

Frontend (build time, Vite):

| Variable | Default | What it does |
| --- | --- | --- |
| `VITE_API_URL` | `http://localhost:8000` | Base URL of the API, baked into the build |

Production values are listed in [[Deployment]].
