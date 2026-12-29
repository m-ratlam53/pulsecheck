# PulseCheck

[![CI](https://github.com/m-ratlam53/pulsecheck/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/m-ratlam53/pulsecheck/actions/workflows/ci.yml)

A self-hosted uptime monitor. Add URLs, and a background worker checks them on a schedule, records latency and uptime, and sends an alert when a site goes down or recovers.

Built with Python 3.13, FastAPI, SQLAlchemy, PostgreSQL and Docker Compose.

![Dashboard with four monitors, one of them down (sample data)](docs/dashboard.png)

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
- A failed check is repeated after 10 seconds, so a single network blip does not trigger an alert.
- Alerts are queued in Postgres and retried with increasing delays for about a day if the webhook is unreachable.
- The API applies database migrations when it starts.

## Configuration

Copy `.env.example` to `.env` to change any of these.

| Variable | Default | Purpose |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | `pulse` | Database password (letters and digits). Set it before the first run |
| `PORT` | `8000` | Port on localhost |
| `RETENTION_DAYS` | `30` | How long check history is kept |
| `WEBHOOK_URL` | empty | Slack-compatible webhook for alerts |
| `FAILURE_THRESHOLD` | `2` | Failed checks in a row before a site is reported as down |
| `APP_PASSWORD` | empty | Password for the dashboard and API. Empty disables the login |
| `DOMAIN` | empty | Public domain, only used for HTTPS (see below) |

## Public access over HTTPS

By default PulseCheck is only reachable from the machine it runs on. To publish it:

1. Point a domain's DNS record at the server and open ports 80 and 443.
2. Set `DOMAIN` and a long random `APP_PASSWORD` in `.env`.
3. Start it with the HTTPS file added:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.https.yml up --build -d
   ```

[Caddy](https://caddyserver.com) then gets and renews the certificate and redirects HTTP to HTTPS. It refuses to start without a password.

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

To run without Docker, start `uvicorn app.main:app` first and then `python -m app.worker`. This uses SQLite and also works on Windows, where the virtual environment is activated with `.venv\Scripts\activate`.

After changing `app/models.py`, create a migration and review it:

```bash
alembic upgrade head
alembic revision --autogenerate -m "Describe the change"
```

Tests use SQLite by default. CI runs them against PostgreSQL, then builds and starts the full Compose stack.

## Security

Set `APP_PASSWORD` to require a login (HTTP Basic, any username). `/health` stays open.

The worker requests any URL it is given, including internal ones, so that it can monitor internal services. Only give the password to people you trust with that. Compose binds the port to localhost only. To expose it, use the HTTPS setup above rather than opening that port. Failed logins are not rate limited, so use a long random password.
