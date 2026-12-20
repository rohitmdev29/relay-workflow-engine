# Run Relay in VS Code on Windows

## Requirements

- Python 3.12 or newer
- VS Code with the Python extension
- PostgreSQL optional for production-like local testing; SQLite is the default
- Docker Desktop optional

## Setup

Open the extracted project root in VS Code. Open **Terminal → New Terminal** and choose PowerShell.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
copy .env.example .env
```

If PowerShell blocks activation:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

Edit `.env`. For a local demo, SQLite is fine. Replace `JWT_SECRET` and `BOOTSTRAP_ADMIN_KEY` with unique random strings. Then:

```powershell
alembic upgrade head
```

## Start three terminals

Terminal 1 — mock external services:

```powershell
python devtools/mock_world.py --port 9210
```

Terminal 2 — API:

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8080
```

Terminal 3 — durable worker:

```powershell
python -m app.worker
```

Open `http://127.0.0.1:8080/console` for the browser UI or `http://127.0.0.1:8080/docs` for Swagger. Call `POST /api/v1/auth/bootstrap` with header `X-Setup-Key` set to the value in `.env`. Then use the returned JWT as `Authorization: Bearer <token>`.

## Batch scripts

- `scripts/setup_windows.bat` — create venv and install packages.
- `scripts/migrate_windows.bat` — run Alembic upgrades.
- `scripts/run_windows.bat` — run API.
- `scripts/run_worker_windows.bat` — run worker.
- `scripts/start_local_windows.bat` — open mock world, API and worker in separate consoles.
- `scripts/test_windows.bat` — run test suite.

## PostgreSQL with Docker

Set the PostgreSQL URL in `.env`, then:

```powershell
docker compose up -d db
alembic upgrade head
```

Run API and worker as above. If using the full compose stack instead, `docker compose up --build` starts all three services.

## Troubleshooting

- `ModuleNotFoundError`: activate `.venv`, then reinstall `requirements.txt`.
- Database missing tables: run `alembic upgrade head` from the project root.
- 403 from bootstrap: check `BOOTSTRAP_ADMIN_KEY` and header spelling; bootstrap only works while no users exist.
- 401: login again and send the JWT as a Bearer token.
- Run remains queued: confirm the worker is running and uses the same `DATABASE_URL` as the API.
- HTTP node fails: check `RELAY_WORLD_URL`, mock world terminal and outbound host allow-list.
- AI node fails: use `RELAY_AI_PROVIDER=rules` for offline tests or configure a valid OpenAI-compatible provider and API key.
