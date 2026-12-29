import base64
import binascii
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db, migrate
from app.models import Check, Monitor, utcnow
from app.schemas import CheckOut, MonitorCreate, MonitorOut

DASHBOARD = Path(__file__).parent / "static" / "index.html"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    migrate()
    yield


app = FastAPI(title="PulseCheck", lifespan=lifespan)
Db = Annotated[Session, Depends(get_db)]


def password_ok(header: str) -> bool:
    """Check an HTTP Basic header. Any username is accepted."""
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        _, _, password = base64.b64decode(encoded).partition(b":")
    except (binascii.Error, ValueError):
        return False
    return secrets.compare_digest(password, settings.app_password.encode())


# Middleware rather than a dependency, so that /docs is covered too.
@app.middleware("http")
async def require_login(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if (
        settings.app_password
        and request.url.path != "/health"
        and not password_ok(request.headers.get("Authorization", ""))
    ):
        return JSONResponse(
            {"detail": "Login required"},
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="PulseCheck", charset="UTF-8"'},
        )
    return await call_next(request)


def get_monitor(monitor_id: int, db: Db) -> Monitor:
    monitor = db.get(Monitor, monitor_id)
    if monitor is None:
        raise HTTPException(404, "Monitor not found")
    return monitor


@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(DASHBOARD)


@app.get("/health")
def health(db: Db) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.get("/api/monitors")
def list_monitors(db: Db) -> list[MonitorOut]:
    uptime = (
        select(
            Check.monitor_id,
            (func.avg(case((Check.is_up, 1.0), else_=0.0)) * 100).label("pct"),
        )
        .where(Check.checked_at >= utcnow() - timedelta(hours=24))
        .group_by(Check.monitor_id)
        .subquery()
    )
    rows = db.execute(
        select(Monitor, uptime.c.pct)
        .outerjoin(uptime, uptime.c.monitor_id == Monitor.id)
        .order_by(Monitor.id)
    )
    result = []
    for monitor, pct in rows:
        out = MonitorOut.model_validate(monitor)
        out.uptime_24h = None if pct is None else round(float(pct), 2)
        result.append(out)
    return result


@app.post("/api/monitors", status_code=201)
def create_monitor(body: MonitorCreate, db: Db) -> MonitorOut:
    monitor = Monitor(
        name=body.name, url=str(body.url), interval_seconds=body.interval_seconds
    )
    db.add(monitor)
    db.commit()
    return MonitorOut.model_validate(monitor)


@app.delete("/api/monitors/{monitor_id}", status_code=204)
def delete_monitor(monitor: Annotated[Monitor, Depends(get_monitor)], db: Db) -> None:
    db.delete(monitor)
    db.commit()


@app.get("/api/monitors/{monitor_id}/checks")
def list_checks(
    monitor: Annotated[Monitor, Depends(get_monitor)],
    db: Db,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[CheckOut]:
    """Most recent checks first."""
    checks = db.scalars(
        select(Check)
        .where(Check.monitor_id == monitor.id)
        .order_by(Check.checked_at.desc())
        .limit(limit)
    )
    return [CheckOut.model_validate(c) for c in checks]
