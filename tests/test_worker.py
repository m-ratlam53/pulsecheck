import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.config import settings
from app.db import SessionLocal, engine
from app.models import Check, Monitor, utcnow
from app.worker import Result, claim_due, probe, prune, record


def add_monitor(db, **values) -> Monitor:
    monitor = Monitor(name="Site", url="https://site.test", interval_seconds=60, **values)
    db.add(monitor)
    db.commit()
    return monitor


def run_probe(handler) -> Result:
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await probe(client, "https://site.test")

    return asyncio.run(go())


@pytest.mark.parametrize(("status", "is_up"), [(200, True), (404, False), (503, False)])
def test_probe_status(status, is_up):
    result = run_probe(lambda _: httpx.Response(status))
    assert (result.is_up, result.status_code) == (is_up, status)


def test_probe_connection_error():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    result = run_probe(refuse)
    assert not result.is_up
    assert result.error == "ConnectError: refused"


def test_probe_timeout(monkeypatch):
    monkeypatch.setattr(settings, "request_timeout", 0.01)

    async def hang(_):
        await asyncio.sleep(5)

    assert run_probe(hang).error == "Timed out"


def test_claim_takes_only_due_monitors_once(db):
    due = add_monitor(db)
    add_monitor(db, next_check_at=utcnow() + timedelta(minutes=5))
    assert [m.id for m in claim_due(db, 10)] == [due.id]
    assert claim_due(db, 10) == []


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="needs row locks")
def test_claim_skips_rows_locked_by_another_worker(db):
    monitor = add_monitor(db)
    with SessionLocal() as other:
        other.get(Monitor, monitor.id, with_for_update=True)
        assert claim_due(db, 10) == []


def test_alerts_only_on_state_change(db):
    monitor_id = add_monitor(db).id
    up, down = Result(is_up=True, status_code=200), Result(is_up=False, status_code=500)
    messages = [record(db, monitor_id, r) for r in (up, down, down, up)]
    assert messages[0] is None
    assert messages[1].startswith("DOWN") and "HTTP 500" in messages[1]
    assert messages[2] is None
    assert messages[3].startswith("UP")


def test_record_ignores_deleted_monitor(db):
    assert record(db, 999, Result(is_up=True)) is None


def test_prune_removes_old_checks(db):
    monitor = add_monitor(db)
    old = utcnow() - timedelta(days=settings.retention_days + 1)
    db.add_all(
        [
            Check(monitor_id=monitor.id, is_up=True, checked_at=old),
            Check(monitor_id=monitor.id, is_up=True),
        ]
    )
    db.commit()
    prune(db)
    assert db.scalar(select(func.count()).select_from(Check)) == 1
