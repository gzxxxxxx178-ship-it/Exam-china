from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import (
    CrawlStatus,
    LocationPrecision,
    LocationType,
    RecruitmentStatus,
    RecruitmentType,
    SourceHealth,
)


class DivisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    level: str
    parent_id: int | None


class LocationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    raw_text: str
    province_code: str | None
    city_code: str | None
    province_name: str | None
    city_name: str | None
    location_type: LocationType
    precision: LocationPrecision
    confidence: float


class PositionFilters(BaseModel):
    province_code: str | None = None
    city_code: str | None = None
    province_name: str | None = None
    city_name: str | None = None
    categories: list[RecruitmentType] | None = None
    statuses: list[RecruitmentStatus] | None = None
    keyword: str | None = None
    year: int | None = None
    education: str | None = None
    major: str | None = None
    political_status: str | None = None
    audience: Literal["graduate", "social", "experience", "no_experience"] | None = None
    favorites_only: bool = False
    include_broader_scope: bool = False


class PositionQuery(PositionFilters):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class FavoriteUpdate(BaseModel):
    is_favorite: bool


class PositionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    from_directory: bool
    batch_id: int
    year: int | None
    is_favorite: bool
    title: str
    position_code: str | None
    employer_name: str | None
    department: str | None
    headcount: int | None
    education: str | None
    degree: str | None
    majors_raw: str | None
    political_status: str | None
    work_experience: str | None
    other_requirements: str | None
    organization_name: str
    batch_title: str
    recruitment_type: RecruitmentType
    status: RecruitmentStatus
    application_start_at: datetime | None
    application_end_at: datetime | None
    source_url: str
    locations: list[LocationOut]


class PositionPage(BaseModel):
    items: list[PositionOut]
    total: int
    page: int
    page_size: int


class PositionDetailOut(PositionOut):
    user_provided: bool
    description: str | None
    institution_nature: str | None
    institution_level: str | None
    position_attribute: str | None
    position_distribution: str | None
    exam_category: str | None
    graduate_year: str | None
    age_requirement: str | None
    household_requirement: str | None
    service_project_experience: str | None
    professional_test_required: str | None
    interview_ratio: str | None
    settlement_location: str | None
    department_website: str | None
    contact_phone: str | None
    audience_type: str | None
    announcement_url: str | None


class CalendarEntry(BaseModel):
    batch_id: int
    batch_title: str
    recruitment_type: RecruitmentType
    title: str
    event_type: str
    start_at: datetime
    end_at: datetime | None
    source_url: str


class CityOptionOut(BaseModel):
    name: str
    code: str | None
    position_count: int


class ProvinceOptionOut(BaseModel):
    name: str
    code: str | None
    position_count: int
    cities: list[CityOptionOut]


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_event_id: str
    event_type: str
    title: str
    start_at: datetime | None
    end_at: datetime | None
    source_url: str
    status: str


class BatchSummaryOut(BaseModel):
    id: int
    source_batch_id: str
    title: str
    year: int | None
    recruitment_type: RecruitmentType
    status: RecruitmentStatus
    organization_name: str
    publish_at: datetime | None
    application_start_at: datetime | None
    application_end_at: datetime | None
    source_url: str
    event_count: int


class BatchDetailOut(BatchSummaryOut):
    events: list[EventOut]
    position_count: int


class SourceCoverageOut(BaseModel):
    id: int
    model_config = ConfigDict(from_attributes=True)

    key: str
    name: str
    category: str
    authority_level: str
    province_code: str | None
    city_code: str | None
    enabled: bool
    position_count: int
    open_count: int
    upcoming_count: int
    provinces: list[str]
    interval_minutes: int | None
    automatic: bool
    access_note: str | None
    last_success_at: datetime | None
    health_status: SourceHealth


class CrawlRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_id: int
    started_at: datetime
    finished_at: datetime | None
    status: CrawlStatus
    fetched_count: int
    parsed_count: int
    new_count: int
    changed_count: int
    error_type: str | None
    error_message: str | None
