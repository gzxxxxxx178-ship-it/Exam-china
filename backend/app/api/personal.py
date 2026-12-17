from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.api.routes import _position_data
from app.db.models import CandidateProfile, JobAlert, Organization, Position, RecruitmentBatch, Subscription
from app.db.session import get_db
from app.schemas import PositionOut, PositionQuery
from app.services.alerts import Rule, lock, sync_alerts
from app.services.matching import Profile, load_profile, recommend, ranked_matches
from app.services.positions import build_position_query
from app.services.export import export_positions

router = APIRouter(prefix="/api")
DB = Annotated[Session, Depends(get_db)]


@router.get("/profile")
def profile(session: DB):
    return load_profile(session)


@router.put("/profile")
def save_profile(session: DB, data: Profile):
    with lock:
        session.merge(CandidateProfile(id=1, data=data.model_dump(exclude_none=True)))
        sync_alerts(session)
    return data


@router.delete("/profile")
def clear_profile(session: DB):
    with lock:
        if current := session.get(CandidateProfile, 1):
            session.delete(current)
        sync_alerts(session)
    return {"ok": True}


class MatchQuery(PositionQuery):
    strict: bool = False


@router.get("/recommendations")
def recommendations(session: DB, filters: Annotated[MatchQuery, Query()]):
    data = load_profile(session)
    if not data:
        raise HTTPException(409, "请先保存报考档案")
    now = datetime.now(UTC)
    items, total = recommend(session, data, filters.model_dump(exclude={"page", "page_size", "strict"}),
                             now, filters.page, filters.page_size, filters.strict)
    return {"total": total, "page": filters.page, "page_size": filters.page_size, "items": [
        {**PositionOut(**_position_data(job, now)).model_dump(), "match": match} for job, match in items
    ]}


@router.get("/recommendations/export")
def export_matches(session: DB, filters: Annotated[MatchQuery, Query()]):
    data = load_profile(session)
    if not data:
        raise HTTPException(409, "请先保存报考档案")
    now = datetime.now(UTC)
    ranked = ranked_matches(session, data, filters.model_dump(exclude={"page", "page_size", "strict"}),
                            now, filters.strict)

    def jobs():
        ids = list(ranked)
        for i in range(0, len(ids), 300):
            group = ids[i:i + 300]
            lookup = {p.id: p for p in session.scalars(build_position_query().where(Position.id.in_(group)))}
            yield from (lookup[key] for key in group if key in lookup)

    return StreamingResponse(
        export_positions(jobs(), now), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="recommendations.xlsx"'},
    )


@router.get("/subscriptions")
def subscriptions(session: DB):
    return [{"id": s.id, "enabled": s.enabled, **s.settings}
            for s in session.scalars(select(Subscription).order_by(Subscription.id.desc()))]


@router.post("/subscriptions", status_code=201)
def subscribe(session: DB, rule: Rule):
    with lock:
        if rule.mode != "all" and not load_profile(session):
            raise HTTPException(409, "请先保存报考档案")
        if rule.filters.statuses:
            raise HTTPException(422, "订阅自动跟踪正在报名和即将报名，请去除状态筛选")
        if session.scalar(select(Subscription.id).filter_by(name=rule.name)):
            raise HTTPException(409, "订阅名称已存在")
        if session.scalar(select(func.count(Subscription.id))) >= 20:
            raise HTTPException(409, "最多可保存 20 条订阅")
        baseline = session.scalar(select(func.max(Position.id))) or 0
        sub = Subscription(name=rule.name, settings=rule.model_dump(mode="json", exclude_none=True),
                           baseline=baseline)
        session.add(sub)
        sync_alerts(session)
        return {"id": sub.id}


def _subscription(session, key):
    if sub := session.get(Subscription, key):
        return sub
    raise HTTPException(404, "订阅不存在")


class Toggle(BaseModel):
    enabled: bool


@router.put("/subscriptions/{key}")
def toggle_subscription(key: int, data: Toggle, session: DB):
    with lock:
        sub = _subscription(session, key)
        if data.enabled and sub.settings["mode"] != "all" and not load_profile(session):
            raise HTTPException(409, "请先保存报考档案")
        sub.enabled = data.enabled
        sync_alerts(session)
    return data


@router.delete("/subscriptions/{key}")
def remove_subscription(key: int, session: DB):
    with lock:
        session.execute(delete(JobAlert).filter_by(subscription_id=key))
        session.delete(_subscription(session, key))
        session.commit()
    return {"ok": True}


@router.post("/alerts/check")
def check(session: DB):
    sync_alerts(session)
    return {"ok": True}


@router.get("/alerts")
def inbox(session: DB, page: int = Query(1, ge=1), unread_only: bool = False):
    query = (select(JobAlert, Subscription.name, Position.title, Position.employer_name, Organization.canonical_name)
             .join(Subscription, Subscription.id == JobAlert.subscription_id)
             .join(Position, Position.id == JobAlert.position_id)
             .join(RecruitmentBatch, RecruitmentBatch.id == Position.batch_id)
             .join(Organization, Organization.id == RecruitmentBatch.organization_id)
             .where(Subscription.enabled))
    unread = query.where(~JobAlert.is_read)
    count = session.scalar(select(func.count()).select_from(unread.subquery()))
    if unread_only:
        query = unread
    rows = session.execute(query.order_by(JobAlert.is_read, JobAlert.id.desc()).offset((page - 1) * 30).limit(31)).all()
    return {"unread": count, "more": len(rows) > 30, "items": [
        {"id": a.id, "subscription": name, "title": title, "employer": employer or org,
         "position_id": a.position_id, "kind": a.kind, "event_at": a.event_at, "is_read": a.is_read}
        for a, name, title, employer, org in rows[:30]
    ]}


class ReadRequest(BaseModel):
    id: int | None = Field(None, gt=0)
    all: bool = False


@router.put("/alerts/read")
def mark_read(data: ReadRequest, session: DB):
    if data.all == (data.id is not None):
        raise HTTPException(422, "请选择一条或全部提醒")
    with lock:
        stmt = update(JobAlert).where(JobAlert.subscription_id.in_(select(Subscription.id).where(Subscription.enabled)))
        session.execute((stmt if data.all else stmt.where(JobAlert.id == data.id)).values(is_read=True))
        session.commit()
    return {"ok": True}
