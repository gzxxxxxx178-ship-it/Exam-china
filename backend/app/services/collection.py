"""One low-frequency collection worker per local ExamDesk service."""
import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from threading import Event

from sqlalchemy import func, select

from app.config import get_settings
from app.crawlers.registry import SCHEDULED
from app.db.models import CrawlRun, SourceRegistry
from app.db.session import SessionLocal
from app.domain.enums import SourceHealth
from app.services.ingestion import run_source
from app.services.alerts import poll_alerts

logger = logging.getLogger(__name__)


def collect_due(factory, settings, *, dry_run=False, stop=None):
    results = []
    for key in SCHEDULED:
        if stop is not None and stop.is_set():
            break
        with factory() as session:
            source = session.scalar(select(SourceRegistry).filter_by(key=key, enabled=True))
            if not source or source.health_status == SourceHealth.PAUSED:
                continue
            # Count failed attempts too. Restarts must not turn a failing site into a hot loop.
            last = session.scalar(select(func.max(CrawlRun.started_at)).filter_by(source_id=source.id))
            if last and last + timedelta(minutes=source.interval_minutes) > datetime.now(UTC):
                continue
            try:
                results.append(asyncio.run(run_source(
                    session, settings, key, max_items=source.crawl_policy["max_items"], dry_run=dry_run,
                    should_stop=stop.is_set if stop is not None else None,
                )))
            except Exception as exc:
                logger.warning("采集 %s 失败：%s", key, exc)
                results.append({"source": key, "error": str(exc)[:500]})
    return results


async def _poll(stop):
    while not stop.is_set():
        try:
            # Excel parsing and SQLite writes must not block the web event loop.
            await asyncio.to_thread(collect_due, SessionLocal, get_settings(), stop=stop)
        except Exception:
            logger.exception("自动采集检查失败，请确认已执行 init-db")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app):
    if not get_settings().auto_collect:
        yield
        return
    stop = Event()
    tasks = [asyncio.create_task(_poll(stop)), asyncio.create_task(poll_alerts(stop))]
    try:
        yield
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
