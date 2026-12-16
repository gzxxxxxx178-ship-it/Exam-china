from datetime import UTC, datetime

from sqlalchemy import Select, and_, case, exists, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Organization, Position, PositionLocation, RecruitmentBatch
from app.domain.enums import (
    LocationPrecision,
    LocationType,
    RecruitmentStatus,
    RecruitmentType,
)
from app.domain.status import APPLICATION_STATES


def application_status_sql(now: datetime):
    """Mirror effective_status for both filtering and source totals."""
    start = RecruitmentBatch.application_start_at
    end = RecruitmentBatch.application_end_at
    status = RecruitmentBatch.status
    return case(
        (status.not_in(APPLICATION_STATES), status),
        (end < now, RecruitmentStatus.CLOSED),
        (start > now, RecruitmentStatus.UPCOMING),
        (start.is_not(None) & end.is_not(None), RecruitmentStatus.OPEN),
        else_=status,
    )


def _area_predicate(
    province_code: str | None,
    city_code: str | None,
    province_name: str | None,
    city_name: str | None,
    include_broader_scope: bool,
):
    province = []
    city = []
    if province_code:
        province.append(PositionLocation.province_code == province_code)
    if province_name:
        province.append(PositionLocation.province_name == province_name)
    if city_code:
        city.append(PositionLocation.city_code == city_code)
    if city_name:
        city.append(PositionLocation.city_name == city_name)
    if not province and not city:
        return None
    conditions = [and_(*province, *city)]
    if include_broader_scope:
        if province and city:
            conditions.append(and_(*province, PositionLocation.precision == LocationPrecision.PROVINCE))
        conditions.append(
            PositionLocation.precision.in_([LocationPrecision.NATIONWIDE, LocationPrecision.UNKNOWN])
        )
    return exists(
        select(PositionLocation.id).where(
            PositionLocation.position_id == Position.id,
            PositionLocation.location_type == LocationType.WORK_LOCATION,
            or_(*conditions),
        )
    )


def build_position_query(
    *,
    now: datetime | None = None,
    province_code: str | None = None,
    city_code: str | None = None,
    province_name: str | None = None,
    city_name: str | None = None,
    categories: list[RecruitmentType] | None = None,
    statuses: list[RecruitmentStatus] | None = None,
    year: int | None = None,
    education: str | None = None,
    political_status: str | None = None,
    major: str | None = None,
    audience: str | None = None,
    favorites_only: bool = False,
    keyword: str | None = None,
    include_broader_scope: bool = False,
) -> Select:
    query = (
        select(Position)
        .join(Position.batch)
        .join(RecruitmentBatch.organization)
        .options(
            selectinload(Position.locations),
            selectinload(Position.batch).selectinload(RecruitmentBatch.organization),
        )
    )
    area = _area_predicate(
        province_code, city_code, province_name, city_name, include_broader_scope
    )
    if area is not None:
        query = query.where(area)
    if categories:
        query = query.where(RecruitmentBatch.recruitment_type.in_(categories))
    if year is not None:
        query = query.where(RecruitmentBatch.year == year)
    if favorites_only:
        query = query.where(Position.is_favorite.is_(True))
    # 按来源的要求原文筛选，不推断考生是否符合全部资格条件。
    for field, value in (
        (Position.education, education),
        (Position.majors_raw, major),
        (Position.political_status, political_status),
    ):
        if value and value.strip():
            term = value.strip()
            match = field.contains(term, autoescape=True)
            if field is Position.education and term == "大专":
                match |= field.contains("专科")
            if term == "不限":
                match |= field.contains("不限制") | field.contains("无要求")
            query = query.where(match)
    if audience == "graduate":
        query = query.where(or_(
            RecruitmentBatch.audience_type.in_(["GRADUATE", "FRESH_GRADUATE"]),
            Position.graduate_year.is_not(None) & Position.graduate_year.not_in(["", "不限"]),
            Position.other_requirements.contains("应届") & ~Position.other_requirements.contains("非应届")
            & ~Position.other_requirements.contains("不限应届"),
        ))
    elif audience == "social":
        query = query.where(or_(
            RecruitmentBatch.audience_type.in_(["SOCIAL", "EXPERIENCED"]),
            Position.other_requirements.contains("社会人员"),
            Position.other_requirements.contains("社会在职"),
            Position.other_requirements.contains("非应届"),
        ))
    elif audience in ("experience", "no_experience"):
        work = func.trim(Position.work_experience)
        unrestricted = work.in_(["无", "不限制", "不限", "无要求", "不要求", "0", "0年", "无工作经验要求"])
        query = query.where(unrestricted if audience == "no_experience" else
                            (~unrestricted & work.not_in(["", "未注明", "未知", "—"])))
    if statuses:
        current = application_status_sql(now or datetime.now(UTC))
        query = query.where(current.in_(statuses))
    if keyword and keyword.strip():
        term = keyword.strip()
        query = query.where(
            or_(
                *(field.icontains(term, autoescape=True) for field in (
                    Position.title, Position.position_code, Position.employer_name,
                    Position.department, Position.majors_raw, Organization.canonical_name,
                )),
            )
        )
    return query.order_by(
        RecruitmentBatch.publish_at.desc().nullslast(), Position.id.desc()
    )


def list_positions(
    session: Session,
    *,
    page: int,
    page_size: int,
    **filters,
) -> tuple[list[Position], int]:
    query = build_position_query(**filters)
    total = session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    items = list(
        session.scalars(query.offset((page - 1) * page_size).limit(page_size)).unique()
    )
    return items, total
