import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.config import settings
from app.db import SessionLocal, engine
from app.models import Alert, Check, Monitor, utcnow
from app.worker import Result, claim_alert, claim_due, deliver, probe, prune, record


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


UP = Result(is_up=True, status_code=200)
DOWN = Result(is_up=False, status_code=500)


def test_alerts_once_when_failure_is_confirmed_and_on_recovery(db):
    monitor_id = add_monitor(db).id
    messages = [record(db, monitor_id, r) for r in (UP, DOWN, DOWN, DOWN, UP, UP)]
    assert [m and m.split(":")[0] for m in messages] == [None, None, "DOWN", None, "UP", None]
    assert "HTTP 500" in messages[2]


def test_single_failure_does_not_alert(db):
    monitor_id = add_monitor(db).id
    assert [record(db, monitor_id, r) for r in (UP, DOWN, UP, DOWN, UP)] == [None] * 5


def test_first_failure_is_rechecked_soon(db):
    monitor = add_monitor(db)
    monitor.interval_seconds = 86_400
    claim_due(db, 10)
    record(db, monitor.id, DOWN)
    soon = select(Monitor.id).where(Monitor.next_check_at <= utcnow() + timedelta(seconds=11))
    assert db.scalar(soon) == monitor.id


def send_alert(alert, status):
    async def go():
        transport = httpx.MockTransport(lambda _: httpx.Response(status))
        async with httpx.AsyncClient(transport=transport) as client:
            await deliver(client, alert)

    asyncio.run(go())


def test_alert_is_kept_until_delivered(db, monkeypatch):
    monkeypatch.setattr(settings, "webhook_url", "https://hook.test")
    monitor_id = add_monitor(db).id
    record(db, monitor_id, DOWN)
    record(db, monitor_id, DOWN)

    alert = claim_alert(db)
    assert alert.message.startswith("DOWN")
    send_alert(alert, 503)
    assert claim_alert(db) is None  # waiting for its retry

    alert.next_attempt_at = utcnow()
    db.commit()
    retry = claim_alert(db)
    assert retry.attempts == 2
    send_alert(retry, 200)
    assert db.scalar(select(func.count()).select_from(Alert)) == 0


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
