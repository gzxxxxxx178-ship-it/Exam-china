import asyncio
from datetime import UTC, datetime
from io import BytesIO
import json

import httpx
from openpyxl import load_workbook
import pytest
from sqlalchemy import select

from app.crawlers.base import RawPayload
from app.crawlers.national_exam import NationalCivilServiceAdapter
from app.db.models import ExamEvent, Organization, Position, RecruitmentBatch, SourceRegistry
from app.domain.enums import RecruitmentStatus, RecruitmentType


@pytest.fixture
def jobs(session, settings):
    source = session.scalar(select(SourceRegistry).filter_by(key="national_civil_service"))
    start = datetime(2026, 10, 15, tzinfo=UTC)
    batch = RecruitmentBatch(
        source_batch_id="national-civil-service-2027", source_id=source.id,
        organization=Organization(canonical_name="某局", organization_type="GOVERNMENT"),
        title="国考", year=2027, recruitment_type=RecruitmentType.CIVIL_SERVICE_NATIONAL,
        source_url="https://example.org/batch", status=RecruitmentStatus.OPEN,
        first_seen_at=start, last_seen_at=start, content_hash="a" * 64,
        application_start_at=start, application_end_at=datetime(2026, 10, 24, 10, tzinfo=UTC),
    )
    batch.positions.extend([
        Position(title="信息岗", education="本科及以上", majors_raw="计算机类、软件工程",
                 political_status="中共党员", work_experience="不限", other_requirements="限应届毕业生",
                 contact_phone="010-123456", description="运维", position_code="00123", headcount=2),
        Position(title="会计岗", education="硕士研究生", majors_raw="会计",
                 political_status="群众", work_experience="两年", other_requirements="社会人员，非应届"),
        Position(title="=1+2", education="专科", majors_raw="专业不限", political_status="不限"),
    ])
    session.add(batch)
    session.flush()
    session.add(ExamEvent(batch_id=batch.id, source_event_id="main", event_type="ANNOUNCEMENT",
                          title="公告", source_url="https://example.org/article", start_at=start))
    session.commit()
    return batch.positions


@pytest.mark.parametrize(("params", "expected"), [
    ({"year": 2026}, []),
    ({"year": 2027, "education": "本科", "political_status": "中共党员", "major": "计算机类",
      "audience": "graduate", "keyword": "00123"}, ["信息岗"]),
    ({"education": "大专", "major": "不限", "political_status": "不限"}, ["=1+2"]),
    ({"audience": "social", "political_status": "群众"}, ["会计岗"]),
    ({"audience": "graduate"}, ["信息岗"]),
    ({"audience": "experience"}, ["会计岗"]),
    ({"audience": "no_experience"}, ["信息岗"]),
    ({"major": "%"}, []),
    ({"keyword": "_"}, []),
])
def test_query_fields(client, jobs, params, expected):
    result = client.get("/api/positions", params=params).json()
    assert result["total"] == len(expected)
    assert [job["title"] for job in result["items"]] == expected


def test_favorites_and_detail(client, jobs):
    route = f"/api/positions/{jobs[0].id}"
    details = client.get(route).json()
    assert details["contact_phone"] == "010-123456"
    assert details["description"] == "运维"
    assert details["announcement_url"] == "https://example.org/article"
    assert not details["is_favorite"]
    for _ in range(2):
        assert client.put(route + "/favorite", json={"is_favorite": True}).status_code == 200
    assert client.get("/api/positions/summary").json() == {"years": [2027], "total": 3, "favorites": 1}
    assert client.get(route).json()["is_favorite"]
    assert client.get("/api/positions?favorites_only=true").json()["total"] == 1
    assert client.get("/api/positions?favorites_only=true&education=硕士").json()["total"] == 0
    assert len(client.get("/api/events/calendar?favorites_only=true").json()) == 1
    client.put(route + "/favorite", json={"is_favorite": False})
    assert not client.get("/api/events/calendar?favorites_only=true").json()
    assert client.get("/api/positions/99999").status_code == 404
    assert client.put("/api/positions/99999/favorite", json={"is_favorite": True}).status_code == 404


def test_export_all_matching_rows_and_preserve_text(client, jobs):
    result = client.get("/api/positions/export?year=2027&page_size=1")
    assert result.status_code == 200
    assert "positions.xlsx" in result.headers["content-disposition"]
    sheet = load_workbook(BytesIO(result.content)).active
    assert sheet.max_row == 4
    cells = {row[1].value: row for row in list(sheet.rows)[1:]}
    assert cells["=1+2"][1].data_type == "s"
    assert cells["信息岗"][2].value == "00123"
    assert cells["信息岗"][15].value == datetime(2026, 10, 15, 8)
    assert sheet.freeze_panes == "B2"
    result = client.get("/api/positions/export?major=计算机&audience=graduate")
    sheet = load_workbook(BytesIO(result.content)).active
    assert sheet.max_row == 2 and sheet["B2"].value == "信息岗"
    result = client.get("/api/positions/export?favorites_only=true")
    assert load_workbook(BytesIO(result.content)).active.max_row == 1


def test_calendar_filters_and_publication_dates(session, client, jobs):
    batch = jobs[0].batch
    for key, kind, status in [
        ("app", "APPLICATION_WINDOW", "SCHEDULED"), ("pay", "PAYMENT", "SCHEDULED"),
        ("written", "WRITTEN_EXAM", "SCHEDULED"), ("interview", "INTERVIEW", "SCHEDULED"),
        ("notice", "INTERVIEW", "PUBLISHED"), ("cancel", "PAYMENT", "CANCELLED"),
        ("ticket", "ADMISSION_TICKET", "SCHEDULED"),
    ]:
        session.add(ExamEvent(batch_id=batch.id, event_type=kind, source_event_id=key,
                              start_at=datetime(2026, 11, 3, tzinfo=UTC), status=status,
                              title=key, source_url="https://example.org/event"))
    session.commit()
    url = "/api/events/calendar"
    data = client.get(url + "?category=CIVIL_SERVICE_NATIONAL&year=2027").json()
    assert [e["title"] for e in data] == ["报名", "interview", "pay", "ticket", "written"]
    assert client.get(url + "?year=2026").json() == []
    batch.status = RecruitmentStatus.CANCELLED
    session.commit()
    assert not client.get(url).json()


def test_real_payment_ticket_and_timed_interview():
    text = ("2026年11月1日0:00至11月6日24:00登录专题网站进行网上报名确认并缴费。"
            "2026年11月23日0:00至11月29日15:00期间登录专题网站打印准考证。"
            "专业科目笔试时间为：2026年11月28日下午14:00。面试时间为2027年2月5日下午2:30。")
    url = "https://example.org/"
    payload = RawPayload(source_item_id="test", source_url=url, canonical_url=url,
                         fetched_at=datetime.now(UTC), http_status=200,
                         body=json.dumps({"article": {"articleTitle": "2027年度公告", "content": text}}).encode())

    async def parse():
        async with httpx.AsyncClient() as client:
            return await NationalCivilServiceAdapter(client).parse(payload)

    parsed = asyncio.run(parse())
    events = {e.event_type: e for e in parsed.events}
    assert events["PAYMENT"].end_at == datetime(2026, 11, 6, 16, tzinfo=UTC)
    assert events["ADMISSION_TICKET"].end_at == datetime(2026, 11, 29, 7, tzinfo=UTC)
    assert events["WRITTEN_EXAM"].start_at == datetime(2026, 11, 28, 6, tzinfo=UTC)
    assert events["INTERVIEW"].start_at == datetime(2027, 2, 5, 6, 30, tzinfo=UTC)
    assert parsed.application_start_at is None
