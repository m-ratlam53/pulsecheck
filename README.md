# PulseCheck

A self-hosted uptime monitor. Add URLs, and a background worker checks them on a schedule, records latency and uptime, and sends an alert when a site goes down or recovers.

Built with Python 3.13, FastAPI, SQLAlchemy, PostgreSQL and Docker Compose.

## Run it

```bash
docker compose up --build
```

- Dashboard: http://localhost:8000
- API docs: http://localhost:8000/docs

## Architecture

```mermaid
flowchart LR
    Browser --> api[api: FastAPI]
    api --> db[(PostgreSQL)]
    worker[worker x N] --> db
    worker --> sites[Monitored sites]
    worker --> hook[Slack webhook]
```

- `api` and `worker` share one Dockerfile and run it with different commands.
- The job queue is a Postgres table. Workers claim due monitors with `SELECT ... FOR UPDATE SKIP LOCKED`, so they scale out without a message broker or duplicate checks:

  ```bash
  docker compose up --scale worker=3
  ```

- The image is a multi-stage build that runs as a non-root user.
- Health checks order the startup: database, then API, then worker.
- On `SIGTERM` the worker finishes running checks before it exits.

## Configuration

Copy `.env.example` to `.env` to change any of these.

| Variable | Default | Purpose |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | `pulse` | Database password (letters and digits). Set it before the first run |
| `PORT` | `8000` | Port on localhost |
| `RETENTION_DAYS` | `30` | How long check history is kept |
| `WEBHOOK_URL` | empty | Slack-compatible webhook for alerts |

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/monitors` | List monitors with status and 24h uptime |
| `POST` | `/api/monitors` | Add a monitor |
| `DELETE` | `/api/monitors/{id}` | Delete a monitor and its history |
| `GET` | `/api/monitors/{id}/checks` | Recent checks |
| `GET` | `/health` | Health check |

```bash
curl -X POST http://localhost:8000/api/monitors \
  -H "Content-Type: application/json" \
  -d '{"name": "Example", "url": "https://example.com", "interval_seconds": 60}'
```

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
ruff check .
```

Tests use SQLite by default. CI runs them against PostgreSQL, then builds and starts the full Compose stack.

## Security

There is no login, and the worker requests any URL it is given, including internal ones. Compose therefore binds the port to localhost only. Put authentication in front of it before exposing it.
