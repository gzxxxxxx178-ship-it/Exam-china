"""Keep the inbox in sync with current, actionable recruitment windows."""
import asyncio
import logging
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, or_, select

from app.db.models import JobAlert, Position, RecruitmentBatch as Batch, Subscription
from app.db.session import SessionLocal
from app.schemas import PositionFilters
from app.services.matching import candidates, evaluate, load_profile

# The desktop service runs one process. Serialize settings changes and worker scans.
lock = RLock()


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=50)
    filters: PositionFilters = Field(default_factory=PositionFilters)
    mode: Literal["all", "smart", "strict"] = "all"
    hours: int = Field(default=24, ge=1, le=168)
    kinds: set[Literal["new", "start", "end"]] = Field(min_length=1)


def _events(row, sub, rule, now, horizon):
    if "new" in rule.kinds and row.id > sub.baseline:
        yield "new", row.created_at
    if "start" in rule.kinds and row.application_start_at and now < row.application_start_at <= horizon:
        yield "start", row.application_start_at
    if "end" in rule.kinds and row.application_end_at and now <= row.application_end_at <= horizon:
        yield "end", row.application_end_at


def _wanted(session, sub, profile, now):
    rule = Rule(**sub.settings)
    if rule.mode != "all" and not profile:
        return
    horizon = now + timedelta(hours=rule.hours)
    conditions = []
    if "new" in rule.kinds:
        conditions.append(Position.id > sub.baseline)
    if "start" in rule.kinds:
        conditions.append(Batch.application_start_at.between(now, horizon))
    if "end" in rule.kinds:
        conditions.append(Batch.application_end_at.between(now, horizon))
    query = candidates(rule.filters.model_dump(), now).where(or_(*conditions)).order_by(None)
    for row in session.execute(query):
        if rule.mode != "all":
            match = evaluate(row, profile)
            if not match or (rule.mode == "strict" and match["review"]):
                continue
        for kind, date in _events(row, sub, rule, now, horizon):
            yield row.id, kind, date


def sync_alerts(session, now=None):
    now = now or datetime.now(UTC)
    with lock:
        session.flush()
        profile = load_profile(session)
        for sub in session.scalars(select(Subscription).where(Subscription.enabled)):
            old = {(a.position_id, a.kind, a.event_at): a.id for a in session.execute(
                select(JobAlert.id, JobAlert.position_id, JobAlert.kind, JobAlert.event_at)
                .filter_by(subscription_id=sub.id)
            )}
            for key in _wanted(session, sub, profile, now):
                if old.pop(key, None) is None:
                    session.add(JobAlert(subscription_id=sub.id, position_id=key[0], kind=key[1], event_at=key[2]))
            if old:
                session.execute(delete(JobAlert).where(JobAlert.id.in_(list(old.values()))))
        session.commit()


def _check():
    with SessionLocal() as session:
        sync_alerts(session)


async def poll_alerts(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(_check)
        except Exception:
            logging.getLogger(__name__).exception("检查订阅失败，请确认已执行 init-db")
        await asyncio.sleep(60)
