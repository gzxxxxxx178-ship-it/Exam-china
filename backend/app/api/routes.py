from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.crawlers.registry import SCHEDULED

from app.db.models import (
    AdministrativeDivision,
    CrawlRun,
    ExamEvent,
    Position,
    PositionLocation,
    RecruitmentBatch,
    SourceRegistry,
)
from app.db.session import get_db
from app.domain.enums import LocationType, RecruitmentStatus, RecruitmentType, SourceHealth
from app.domain.status import effective_status
from app.schemas import (
    BatchDetailOut,
    BatchSummaryOut,
    CityOptionOut,
    CrawlRunOut,
    DivisionOut,
    CalendarEntry,
    FavoriteUpdate,
    PositionDetailOut,
    PositionFilters,
    PositionQuery,
    PositionOut,
    PositionPage,
    ProvinceOptionOut,
    SourceCoverageOut,
)
from app.services.positions import application_status_sql, build_position_query, list_positions
from app.services.export import export_positions


router = APIRouter()


def _batch_status(batch: RecruitmentBatch, now: datetime) -> RecruitmentStatus:
    return effective_status(batch.status, batch.application_start_at, batch.application_end_at, now)


@router.get("/health")
def health(session: Annotated[Session, Depends(get_db)]) -> dict[str, str]:
    session.execute(text("SELECT 1"))
    return {"status": "ok"}


@router.get("/api/divisions", response_model=list[DivisionOut])
def divisions(
    session: Annotated[Session, Depends(get_db)],
    parent_code: str | None = None,
    level: str | None = None,
) -> list[AdministrativeDivision]:
    query = select(AdministrativeDivision).where(AdministrativeDivision.valid_to.is_(None))
    if parent_code:
        parent_id = select(AdministrativeDivision.id).where(
            AdministrativeDivision.code == parent_code,
            AdministrativeDivision.valid_to.is_(None),
        )
        query = query.where(AdministrativeDivision.parent_id == parent_id.scalar_subquery())
    if level:
        query = query.where(AdministrativeDivision.level == level.upper())
    return list(session.scalars(query.order_by(AdministrativeDivision.code)))


@router.get("/api/location-options", response_model=list[ProvinceOptionOut])
def location_options(
    session: Annotated[Session, Depends(get_db)],
    categories: Annotated[list[RecruitmentType] | None, Query()] = None,
) -> list[ProvinceOptionOut]:
    query = (
        select(
            PositionLocation.province_name,
            PositionLocation.province_code,
            PositionLocation.city_name,
            PositionLocation.city_code,
            func.count(PositionLocation.position_id),
        )
        .select_from(PositionLocation)
        .join(Position)
        .join(RecruitmentBatch)
        .where(
            PositionLocation.location_type == LocationType.WORK_LOCATION,
            PositionLocation.province_name.is_not(None),
        )
        .group_by(
            PositionLocation.province_name,
            PositionLocation.province_code,
            PositionLocation.city_name,
            PositionLocation.city_code,
        )
        .order_by(PositionLocation.province_code, PositionLocation.city_name)
    )
    if categories:
        query = query.where(RecruitmentBatch.recruitment_type.in_(categories))
    rows = session.execute(query).all()
    grouped: dict[tuple[str, str | None], dict[str, object]] = {}
    for province_name, province_code, city_name, city_code, count in rows:
        key = (province_name, province_code)
        item = grouped.setdefault(
            key,
            {
                "name": province_name,
                "code": province_code,
                "position_count": 0,
                "cities": [],
            },
        )
        item["position_count"] += count
        if city_name:
            # 职位来源有时为同一地市提供不同的行政代码。前端按名称筛选，
            # 因此这里合并同名地市，避免下拉框出现重复项。
            cities = item["cities"]
            existing = next((city for city in cities if city.name == city_name), None)
            if existing:
                existing.position_count += count
                if existing.code is None and city_code:
                    existing.code = city_code
            else:
                cities.append(
                    CityOptionOut(name=city_name, code=city_code, position_count=count)
                )
    return [ProvinceOptionOut(**item) for item in grouped.values()]


def _position_data(item: Position, now: datetime) -> dict:
    batch = item.batch
    return {
        **{column.name: getattr(item, column.name) for column in Position.__table__.columns},
        "year": batch.year,
        "organization_name": batch.organization.canonical_name,
        "batch_title": batch.title,
        "recruitment_type": batch.recruitment_type,
        "status": _batch_status(batch, now),
        "application_start_at": batch.application_start_at,
        "application_end_at": batch.application_end_at,
        "source_url": item.listing_url,
        "from_directory": item.from_directory,
        "locations": item.locations,
    }


@router.get("/api/positions")
def positions(
    session: Annotated[Session, Depends(get_db)], filters: Annotated[PositionQuery, Query()]
) -> PositionPage:
    now = datetime.now(UTC)
    items, total = list_positions(session, now=now, **filters.model_dump())
    return PositionPage(
        items=[PositionOut(**_position_data(item, now)) for item in items],
        total=total, page=filters.page, page_size=filters.page_size,
    )


@router.get("/api/positions/summary")
def position_summary(session: Annotated[Session, Depends(get_db)]) -> dict:
    total, favorites = session.execute(
        select(func.count(Position.id), func.count(Position.id).filter(Position.is_favorite))
    ).one()
    years = session.scalars(
        select(RecruitmentBatch.year).where(RecruitmentBatch.year.is_not(None))
        .distinct().order_by(RecruitmentBatch.year.desc())
    )
    return {"total": total, "favorites": favorites, "years": list(years)}


@router.get("/api/positions/export")
def download_positions(
    session: Annotated[Session, Depends(get_db)], filters: Annotated[PositionFilters, Query()]
) -> StreamingResponse:
    now = datetime.now(UTC)
    query = build_position_query(now=now, **filters.model_dump())
    chunks = export_positions(session.scalars(query.execution_options(yield_per=300)), now)
    return StreamingResponse(
        chunks, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="positions.xlsx"'},
    )


def _position(session: Session, position_id: int) -> Position:
    item = session.get(Position, position_id)
    if item is None:
        raise HTTPException(404, "岗位不存在")
    return item


@router.get("/api/positions/{position_id}")
def position_detail(position_id: int, session: Annotated[Session, Depends(get_db)]) -> PositionDetailOut:
    item = _position(session, position_id)
    announcement = session.scalar(
        select(ExamEvent.source_url).where(
            ExamEvent.batch_id == item.batch_id, ExamEvent.event_type == "ANNOUNCEMENT"
        ).order_by(ExamEvent.start_at, ExamEvent.id)
    )
    return PositionDetailOut(
        **_position_data(item, datetime.now(UTC)), audience_type=item.batch.audience_type,
        announcement_url=announcement,
        user_provided=item.batch.source_batch_id.startswith("manual-"),
    )


@router.put("/api/positions/{position_id}/favorite")
def update_favorite(
    position_id: int, data: FavoriteUpdate, session: Annotated[Session, Depends(get_db)]
) -> FavoriteUpdate:
    item = _position(session, position_id)
    item.is_favorite = data.is_favorite
    session.commit()
    return data


@router.get("/api/events/calendar")
def exam_calendar(
    session: Annotated[Session, Depends(get_db)], category: RecruitmentType | None = None,
    year: int | None = None, favorites_only: bool = False,
) -> list[CalendarEntry]:
    # 报名以批次最新窗口为准，避免延期后仍显示旧截止日期。
    query = select(RecruitmentBatch).where(RecruitmentBatch.status != RecruitmentStatus.CANCELLED)
    if category:
        query = query.where(RecruitmentBatch.recruitment_type == category)
    if year is not None:
        query = query.where(RecruitmentBatch.year == year)
    if favorites_only:
        query = query.where(RecruitmentBatch.positions.any(Position.is_favorite))
    batches = {b.id: b for b in session.scalars(query)}
    entries = []
    for b in batches.values():
        if b.application_start_at or b.application_end_at:
            entries.append(CalendarEntry(
                batch_id=b.id, batch_title=b.title, recruitment_type=b.recruitment_type,
                title="报名" if b.application_start_at else "报名截止", event_type="APPLICATION_WINDOW",
                start_at=b.application_start_at or b.application_end_at, end_at=b.application_end_at,
                source_url=b.source_url,
            ))
    events = session.scalars(
        select(ExamEvent).where(
            ExamEvent.batch_id.in_(batches.keys()), ExamEvent.start_at.is_not(None),
            ExamEvent.status.not_in(["CANCELLED", "PUBLISHED"]),
            ExamEvent.event_type.in_(["APPLICATION_WINDOW", "PAYMENT", "ADMISSION_TICKET",
                                     "WRITTEN_EXAM", "INTERVIEW"]),
        )
    )
    for event in events:
        b = batches[event.batch_id]
        if event.event_type == "APPLICATION_WINDOW" and (b.application_start_at or b.application_end_at):
            continue
        # 旧版国考公告本身的 start_at 是发布日期，不能当作笔试或面试日期。
        if b.recruitment_type == RecruitmentType.CIVIL_SERVICE_NATIONAL and (
            f"ArticleId={event.source_event_id}&" in event.source_url
        ):
            continue
        entries.append(CalendarEntry(
            batch_id=b.id, batch_title=b.title, recruitment_type=b.recruitment_type,
            title=event.title, event_type=event.event_type, start_at=event.start_at,
            end_at=event.end_at, source_url=event.source_url,
        ))
    return sorted(entries, key=lambda entry: (entry.start_at, entry.batch_id, entry.title))


@router.get("/api/batches", response_model=list[BatchSummaryOut])
def batches(
    session: Annotated[Session, Depends(get_db)],
    category: RecruitmentType | None = None,
    year: int | None = None,
) -> list[BatchSummaryOut]:
    now = datetime.now(UTC)
    event_count = (
        select(func.count(ExamEvent.id))
        .where(ExamEvent.batch_id == RecruitmentBatch.id)
        .correlate(RecruitmentBatch)
        .scalar_subquery()
    )
    query = select(RecruitmentBatch, event_count).options(
        selectinload(RecruitmentBatch.organization)
    )
    if category:
        query = query.where(RecruitmentBatch.recruitment_type == category)
    if year:
        query = query.where(RecruitmentBatch.year == year)
    rows = session.execute(
        query.order_by(RecruitmentBatch.publish_at.desc().nullslast())
    ).all()
    return [
        BatchSummaryOut(
            id=batch.id,
            source_batch_id=batch.source_batch_id,
            title=batch.title,
            year=batch.year,
            recruitment_type=batch.recruitment_type,
            status=_batch_status(batch, now),
            organization_name=batch.organization.canonical_name,
            publish_at=batch.publish_at,
            application_start_at=batch.application_start_at,
            application_end_at=batch.application_end_at,
            source_url=batch.source_url,
            event_count=count,
        )
        for batch, count in rows
    ]


@router.get("/api/batches/{batch_id}", response_model=BatchDetailOut)
def batch_detail(
    batch_id: int, session: Annotated[Session, Depends(get_db)]
) -> BatchDetailOut:
    batch = session.scalar(
        select(RecruitmentBatch)
        .where(RecruitmentBatch.id == batch_id)
        .options(
            selectinload(RecruitmentBatch.organization),
        )
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="招聘批次不存在")
    events = list(
        session.scalars(
            select(ExamEvent)
            .where(ExamEvent.batch_id == batch_id)
            .order_by(ExamEvent.start_at.asc().nullslast(), ExamEvent.id)
        )
    )
    return BatchDetailOut(
        id=batch.id,
        source_batch_id=batch.source_batch_id,
        title=batch.title,
        year=batch.year,
        recruitment_type=batch.recruitment_type,
        status=_batch_status(batch, datetime.now(UTC)),
        organization_name=batch.organization.canonical_name,
        publish_at=batch.publish_at,
        application_start_at=batch.application_start_at,
        application_end_at=batch.application_end_at,
        source_url=batch.source_url,
        event_count=len(events),
        events=events,
        position_count=session.scalar(select(func.count(Position.id)).where(Position.batch_id == batch_id)),
    )


@router.get("/api/sources/coverage", response_model=list[SourceCoverageOut])
def source_coverage(
    session: Annotated[Session, Depends(get_db)],
) -> list[SourceCoverageOut]:
    sources = list(session.scalars(select(SourceRegistry).order_by(SourceRegistry.key)))
    current = application_status_sql(datetime.now(UTC))
    counts = {
        source_id: (total, opened, upcoming)
        for source_id, total, opened, upcoming in session.execute(
            select(
                RecruitmentBatch.source_id, func.count(Position.id),
                func.count(Position.id).filter(current == RecruitmentStatus.OPEN),
                func.count(Position.id).filter(current == RecruitmentStatus.UPCOMING),
            ).join(Position).group_by(RecruitmentBatch.source_id)
        )
    }
    regions = {}
    for source_id, name in session.execute(
        select(RecruitmentBatch.source_id, PositionLocation.province_name)
        .select_from(RecruitmentBatch).join(Position).join(PositionLocation)
        .where(PositionLocation.location_type == LocationType.WORK_LOCATION,
               PositionLocation.province_name.is_not(None))
        .distinct().order_by(PositionLocation.province_name)
    ):
        regions.setdefault(source_id, []).append(name)
    return [
        SourceCoverageOut(
            id=source.id,
            key=source.key,
            name=source.name,
            category=source.category,
            authority_level=source.authority_level,
            province_code=source.province_code,
            city_code=source.city_code,
            enabled=source.enabled,
            position_count=counts.get(source.id, (0, 0, 0))[0],
            open_count=counts.get(source.id, (0, 0, 0))[1],
            upcoming_count=counts.get(source.id, (0, 0, 0))[2],
            provinces=regions.get(source.id, []),
            interval_minutes=source.interval_minutes if source.key in SCHEDULED else None,
            automatic=(get_settings().auto_collect and source.key in SCHEDULED and source.enabled
                       and source.health_status != SourceHealth.PAUSED),
            access_note=source.crawl_policy.get("access_note"),
            last_success_at=source.last_success_at,
            health_status=source.health_status,
        )
        for source in sources
    ]


@router.get("/api/crawl-runs", response_model=list[CrawlRunOut])
def crawl_runs(
    session: Annotated[Session, Depends(get_db)],
    source_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[CrawlRun]:
    query = select(CrawlRun)
    if source_id is not None:
        query = query.where(CrawlRun.source_id == source_id)
    return list(session.scalars(query.order_by(CrawlRun.started_at.desc()).limit(limit)))
