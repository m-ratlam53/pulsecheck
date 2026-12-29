from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

from app.db import Base, engine, get_db
from app.models import Check, Monitor, utcnow
from app.schemas import CheckOut, MonitorCreate, MonitorOut

DASHBOARD = Path(__file__).parent / "static" / "index.html"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="PulseCheck", lifespan=lifespan)
Db = Annotated[Session, Depends(get_db)]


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
