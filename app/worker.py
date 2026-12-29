"""Background worker: claims due monitors, requests them, stores the results."""

import asyncio
import logging
import signal
import time
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import Alert, Check, Monitor, utcnow

log = logging.getLogger("pulsecheck.worker")

TICK_SECONDS = 1.0
PRUNE_EVERY_SECONDS = 3600
# A failure is confirmed quickly, even for monitors with a long interval.
RECHECK_SECONDS = 10
ALERT_RETRY_SECONDS = 30
ALERT_RETRY_MAX_SECONDS = 3600
ALERT_MAX_AGE = timedelta(days=1)


@dataclass
class Result:
    is_up: bool
    status_code: int | None = None
    latency_ms: float | None = None
    error: str | None = None


def claim_due(db: Session, limit: int) -> list[Monitor]:
    """Lock due monitors and push their next check forward.

    SKIP LOCKED lets several workers poll the same table without two of them
    picking up the same monitor.
    """
    now = utcnow()
    monitors = list(
        db.scalars(
            select(Monitor)
            .where(Monitor.next_check_at <= now)
            .order_by(Monitor.next_check_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    for monitor in monitors:
        monitor.next_check_at = now + timedelta(seconds=monitor.interval_seconds)
    db.commit()
    return monitors


async def probe(client: httpx.AsyncClient, url: str) -> Result:
    start = time.perf_counter()
    try:
        # Cap the whole request: httpx timeouts only cover each phase.
        async with asyncio.timeout(settings.request_timeout):
            # Streaming returns once headers arrive, so large bodies are skipped.
            async with client.stream("GET", url) as response:
                status = response.status_code
    except TimeoutError:
        return Result(is_up=False, error="Timed out")
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        return Result(is_up=False, error=f"{type(exc).__name__}: {exc}"[:200])
    latency = round((time.perf_counter() - start) * 1000, 1)
    return Result(is_up=status < 400, status_code=status, latency_ms=latency)


def record(db: Session, monitor_id: int, result: Result) -> str | None:
    """Store a result. Returns an alert message if the monitor changed state.

    The alert is queued in the same transaction, so a crash cannot lose it.
    """
    monitor = db.get(Monitor, monitor_id, with_for_update=True)
    if monitor is None:  # deleted while the request was in flight
        return None

    now = utcnow()
    db.add(
        Check(
            monitor_id=monitor_id,
            checked_at=now,
            is_up=result.is_up,
            status_code=result.status_code,
            latency_ms=result.latency_ms,
            error=result.error,
        )
    )
    monitor.is_up = result.is_up
    monitor.last_checked_at = now
    monitor.last_latency_ms = result.latency_ms

    message = None
    if result.is_up:
        if monitor.failures >= settings.failure_threshold:
            message = f"UP: {monitor.name} ({monitor.url}) recovered"
        monitor.failures = 0
    else:
        monitor.failures += 1
        if monitor.failures == settings.failure_threshold:
            reason = result.error or f"HTTP {result.status_code}"
            message = f"DOWN: {monitor.name} ({monitor.url}): {reason}"
        elif monitor.failures < settings.failure_threshold:
            delay = min(RECHECK_SECONDS, monitor.interval_seconds)
            monitor.next_check_at = now + timedelta(seconds=delay)

    if message:
        # Delivery can be delayed by retries, so say when it happened.
        message += f" [{now:%Y-%m-%d %H:%M:%S} UTC]"
        if settings.webhook_url:
            db.add(Alert(message=message))
    db.commit()
    return message


def claim_alert(db: Session) -> Alert | None:
    """Take one due alert and schedule its retry in case delivery fails."""
    now = utcnow()
    alert = db.scalar(
        select(Alert)
        .where(Alert.next_attempt_at <= now)
        .order_by(Alert.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if alert is not None:
        delay = min(ALERT_RETRY_SECONDS * 2**alert.attempts, ALERT_RETRY_MAX_SECONDS)
        alert.next_attempt_at = now + timedelta(seconds=delay)
        alert.attempts += 1
    db.commit()
    return alert


async def deliver(client: httpx.AsyncClient, alert: Alert) -> None:
    try:
        async with asyncio.timeout(settings.request_timeout):
            response = await client.post(settings.webhook_url, json={"text": alert.message})
        response.raise_for_status()
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL) as exc:
        # Log the type only: the message would contain the secret webhook URL.
        log.error(
            "Webhook delivery failed (attempt %d), will retry: %s",
            alert.attempts,
            type(exc).__name__,
        )
        return
    with SessionLocal() as db:
        db.execute(delete(Alert).where(Alert.id == alert.id))
        db.commit()


async def check(client: httpx.AsyncClient, monitor: Monitor) -> None:
    result = await probe(client, monitor.url)
    with SessionLocal() as db:
        message = record(db, monitor.id, result)
    if message:
        log.warning(message)


def prune(db: Session) -> None:
    cutoff = utcnow() - timedelta(days=settings.retention_days)
    db.execute(delete(Check).where(Check.checked_at < cutoff))
    db.execute(delete(Alert).where(Alert.created_at < utcnow() - ALERT_MAX_AGE))
    db.commit()


async def run(stop: asyncio.Event) -> None:
    running: set[asyncio.Task[None]] = set()
    next_prune = 0.0

    def start(work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        running.add(task)
        task.add_done_callback(running.discard)

    headers = {"User-Agent": "PulseCheck/1.0"}
    async with httpx.AsyncClient(
        timeout=settings.request_timeout, follow_redirects=True, headers=headers
    ) as client:
        log.info("Worker started")
        while not stop.is_set():
            try:
                if time.monotonic() >= next_prune:
                    with SessionLocal() as db:
                        prune(db)
                    next_prune = time.monotonic() + PRUNE_EVERY_SECONDS

                # Only claim what can start now; the rest stays for other workers.
                free = settings.max_concurrency - len(running)
                if free > 0:
                    with SessionLocal() as db:
                        due = claim_due(db, free)
                    for monitor in due:
                        start(check(client, monitor))

                # One per tick: Slack accepts about one message per second.
                if settings.webhook_url:
                    with SessionLocal() as db:
                        alert = claim_alert(db)
                    if alert:
                        start(deliver(client, alert))
            except Exception:
                log.exception("Tick failed, retrying")
            try:
                await asyncio.wait_for(stop.wait(), TICK_SECONDS)
            except TimeoutError:
                pass
        log.info("Stopping, waiting for %d running tasks", len(running))
        await asyncio.gather(*running, return_exceptions=True)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    await run(stop)


if __name__ == "__main__":
    asyncio.run(main())
