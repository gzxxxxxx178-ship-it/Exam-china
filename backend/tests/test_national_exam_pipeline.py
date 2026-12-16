import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.crawlers.base import DiscoveredItem, RawPayload
from app.crawlers.national_exam import NationalCivilServiceAdapter, _application_window
from app.db.models import ExamEvent, RawDocument, RecruitmentBatch, Revision
from app.domain.enums import RecruitmentStatus
from app.domain.status import effective_status
from app.services.ingestion import run_source


# 国考官网公告节选，保留与报名易混淆的注册认证窗口。
ARTICLE = "8a81f6d1a129c3d401a132b7f658007d"
URL = f"http://dl.scs.gov.cn/api/article/{ARTICLE}"
START = datetime(2026, 10, 15, 0, tzinfo=UTC)
END = datetime(2026, 10, 24, 10, tzinfo=UTC)


@pytest.fixture
def payload():
    return RawPayload(
        source_item_id=ARTICLE,
        source_url=URL,
        canonical_url=URL,
        fetched_at=datetime(2026, 10, 13, tzinfo=UTC),
        http_status=200,
        body=(Path(__file__).parent / "fixtures/national_exam_2027.json").read_bytes(),
    )


def test_2027_official_notice(payload):
    async def parse():
        async with httpx.AsyncClient() as client:
            return await NationalCivilServiceAdapter(client).parse(payload)

    parsed = asyncio.run(parse())
    assert parsed.source_batch_id == "national-civil-service-2027"
    assert (parsed.application_start_at, parsed.application_end_at) == (START, END)
    events = {e.event_type: e for e in parsed.events}
    assert events["APPLICATION_WINDOW"].end_at == END
    assert events["WRITTEN_EXAM"].start_at == datetime(2026, 11, 29, 1, tzinfo=UTC)


def test_registration_is_not_application():
    text = "注册认证的时间为2026年10月14日8:00至10月23日18:00。"
    assert _application_window(text) == (None, None)
    assert _application_window(text + "报名时间为：2026年10月15日8：00至2026年10月24日18：00") == (START, END)
    assert _application_window("报考者可于2026年10月15日8:00至10月24日18:00查询成绩。") == (None, None)
    with pytest.raises(ValueError, match="截止时间"):
        _application_window("报名时间为2026年10月25日8:00至10月24日18:00")


@pytest.mark.parametrize(("now", "expected"), [
    (START - timedelta(seconds=1), "UPCOMING"),
    (START, "OPEN"),
    (END, "OPEN"),
    (END + timedelta(seconds=1), "CLOSED"),
])
def test_application_window_boundaries(now, expected):
    assert effective_status(RecruitmentStatus.CLOSED, START, END, now) == expected
    for stage in (RecruitmentStatus.EXAM, RecruitmentStatus.CANCELLED, RecruitmentStatus.RESULT):
        assert effective_status(stage, START, END, now) == stage


def test_repeated_crawl_and_deadline_extension(session, settings, monkeypatch, payload):
    class Clock(datetime):
        instant = START - timedelta(days=1)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr("app.services.ingestion.datetime", Clock)
    monkeypatch.setattr("app.crawlers.national_exam.datetime", Clock)
    item = DiscoveredItem(source_item_id=ARTICLE, url=URL)
    monkeypatch.setattr(NationalCivilServiceAdapter, "discover", AsyncMock(return_value=[item]))
    monkeypatch.setattr(NationalCivilServiceAdapter, "fetch", AsyncMock(return_value=payload))

    def crawl():
        result = asyncio.run(run_source(session, settings, "national_civil_service"))
        session.expire_all()
        return result, session.scalars(select(RecruitmentBatch)).one()

    result, batch = crawl()
    assert result["new"] == 1 and batch.status == "UPCOMING"
    # 模拟 v1 已保存同一份原文、漏掉报名窗口的旧库。
    session.scalars(select(RawDocument)).one().parser_version = "national-exam-json-v1"
    batch.application_start_at = batch.application_end_at = None
    batch.status = RecruitmentStatus.CLOSED
    session.delete(session.scalar(select(ExamEvent).filter_by(event_type="APPLICATION_WINDOW")))
    session.commit()
    Clock.instant = START
    result, batch = crawl()
    assert batch.status == "OPEN" and batch.application_end_at == END
    assert result["changed"] == 1
    assert session.scalars(select(RawDocument)).one().parser_version == NationalCivilServiceAdapter.parser_version
    assert not session.scalars(select(Revision)).all()
    assert len(session.scalars(select(ExamEvent)).all()) == 3
    Clock.instant = END + timedelta(hours=1)
    result, batch = crawl()
    assert result["changed"] == 1 and batch.status == "CLOSED"
    assert crawl()[0]["changed"] == 0
    payload.body = payload.body.replace("10月24日".encode(), "10月25日".encode())
    payload.fetched_at = Clock.instant
    result, batch = crawl()
    assert batch.status == "OPEN" and batch.application_end_at == END + timedelta(days=1)
    assert len(session.scalars(select(Revision)).all()) == 1
    batch.status = RecruitmentStatus.CANCELLED
    session.commit()
    assert crawl()[1].status == "CANCELLED"
