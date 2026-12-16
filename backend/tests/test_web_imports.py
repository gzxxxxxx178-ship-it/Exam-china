import json
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import select

from app.config import get_settings
from app.crawlers.base import DiscoveredItem
from app.crawlers.national_exam import NationalCivilServiceAdapter
from app.db.models import CrawlRun, Position, RawDocument, RecruitmentBatch, SourceRegistry
from app.importers.state_grid_pdf import StateGridPdfDocument, StateGridPdfRow
from app.main import app


BATCH = {"title": "济南市招聘", "year": 2027, "category": "PUBLIC_INSTITUTION"}
COLUMNS = ["职位代码", "岗位名称", "单位", "工作地点", "招录人数"]
JOB = ["001", "科员", "示例单位", "山东省济南市历下区", 2]


@pytest.fixture(autouse=True)
def isolated_uploads(client, settings, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)


def workbook(*rows, book=None):
    book = book or Workbook()
    for row in rows:
        book.active.append(row)
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def upload(client, body, options=BATCH, *, token=None, name="岗位.xlsx"):
    step = "preview" if token is None else "confirm"
    return client.post(
        "/api/imports/" + step, files={"file": (name, body)},
        data={"options": json.dumps(options), "token": token or ""},
    )


def test_template_round_trip_and_favorites(client, settings, session):
    template = client.get("/api/imports/template")
    book = load_workbook(BytesIO(template.content))
    assert [c.value for c in book.active[1]][:5] == COLUMNS
    body = workbook(JOB, book=book)
    options = dict(BATCH, start="2027-03-01T09:00", end="2027-03-05T16:00", url="https://example.org/job")
    preview = upload(client, body, options).json()
    assert preview["dry_run"] and preview["inserted"] == 1
    assert preview["samples"][0]["code"] == "001" and preview["headcount"] == 2
    assert session.scalar(select(RecruitmentBatch)) is None
    assert session.scalar(select(SourceRegistry).filter_by(adapter_key="local_workbook")) is None
    assert not list(settings.raw_data_path.rglob("*.xlsx"))

    saved = upload(client, body, options, token=preview["token"]).json()
    assert saved["created_batch"] and not saved["dry_run"]
    assert len(list(settings.raw_data_path.rglob("*.xlsx"))) == 1
    event, = client.get("/api/events/calendar").json()
    assert event["start_at"] == "2027-03-01T01:00:00Z"
    assert event["source_url"] == options["url"]
    item, = client.get("/api/positions?categories=PUBLIC_INSTITUTION&year=2027").json()["items"]
    assert item["position_code"] == "001" and item["locations"][0]["city_name"] == "济南市"
    url = "/api/positions/" + str(item["id"])
    assert client.put(url + "/favorite", json={"is_favorite": True}).is_success
    assert upload(client, body, options, token=preview["token"]).status_code == 409
    again = upload(client, body).json()
    assert again["unchanged"] == 1
    assert upload(client, body, token=again["token"]).is_success
    assert len(session.scalars(select(RawDocument)).all()) == 1

    changed = workbook(COLUMNS, ["001", "技术岗", "示例单位", "待核对地点", None])
    update = upload(client, changed).json()
    assert update["updated"] == 1 and update["unmatched_location_count"] == 1
    assert update["headcount"] is None
    assert upload(client, changed, token=update["token"]).is_success
    detail = client.get(url).json()
    assert detail["user_provided"] and detail["is_favorite"] and detail["title"] == "技术岗"
    assert detail["locations"][0]["raw_text"] == "待核对地点"
    assert client.get("/api/events/calendar?favorites_only=true").json() == [event]


def test_confirmation_bound_to_upload_and_batch(client, session):
    body = workbook(COLUMNS, JOB)
    token = upload(client, body).json()["token"]
    edited = workbook(COLUMNS, JOB, ["002", *JOB[1:]])
    for content, options, name, signature in [
        (body, BATCH, "岗位.xlsx", ""),
        (body, BATCH, "其他.xlsx", token),
        (body, dict(BATCH, year=2026), "岗位.xlsx", token),
        (edited, BATCH, "岗位.xlsx", token),
    ]:
        assert upload(client, content, options, token=signature, name=name).status_code == 409
    assert session.scalar(select(Position)) is None
    assert session.scalar(select(RawDocument)) is None


@pytest.mark.parametrize("rows, error", [
    ([COLUMNS], "没有岗位数据"),
    ([COLUMNS[:3], JOB], "工作地点"),
    ([COLUMNS + ["岗位代码"], JOB], "列名重复"),
    ([COLUMNS, JOB, JOB], "第 3 行职位代码重复"),
    ([COLUMNS, ["", *JOB[1:]]], "不能为空"),
    ([COLUMNS, [*JOB[:4], "=1+2"]], "有公式"),
    ([COLUMNS, [*JOB[:4], -1]], "正整数"),
])
def test_invalid_workbook(client, rows, error):
    result = upload(client, workbook(*rows))
    assert result.status_code == 422 and error in result.json()["detail"]


@pytest.mark.parametrize("overrides", [
    {"category": "CIVIL_SERVICE_NATIONAL"}, {"year": 1990}, {"title": "  "},
    {"url": "file:///example"}, {"url": "https://user@example.org/"},
    {"start": "2027-03-02T08:00", "end": "2027-03-01T08:00"},
])
def test_invalid_batch(client, overrides):
    assert upload(client, workbook(COLUMNS, JOB), BATCH | overrides).status_code == 422


def test_file_validation(client, monkeypatch):
    book = Workbook()
    book.create_sheet()
    assert "一个工作表" in upload(client, workbook(COLUMNS, JOB, book=book)).json()["detail"]
    for name in ("岗位.csv", "../岗位.xlsx", "CON.xlsx", "损坏.xlsx"):
        assert upload(client, b"invalid", name=name).status_code == 422
    monkeypatch.setattr("app.api.imports.LIMIT", 4)
    assert upload(client, b"12345").status_code == 413


def test_grid_preview_and_confirm(client, monkeypatch):
    row = StateGridPdfRow("南昌市", "某公司", "电工类", "本科")
    doc = StateGridPdfDocument("江西科晨2027年招聘", 2027, [row, row])
    monkeypatch.setattr("app.importers.state_grid_pdf.parse_state_grid_pdf", lambda _: doc)
    preview = upload(client, b"pdf", {}, name="需求.pdf").json()
    assert preview["positions"] == preview["duplicate_rows"] == 1
    assert preview["samples"][0]["address"] == "南昌市"
    result = upload(client, b"pdf", {}, name="需求.pdf", token=preview["token"])
    assert result.json()["inserted"] == 1


@pytest.mark.parametrize("items", [
    [], [DiscoveredItem(source_item_id="1", url="https://example.org/", title_hint="面试公告")],
])
def test_no_announcements_records_failed_run(client, session, monkeypatch, items):
    discover = AsyncMock(return_value=items)
    monkeypatch.setattr(NationalCivilServiceAdapter, "discover", discover)
    url = "/api/imports/national-announcement"
    assert client.post(url).status_code == 422
    discover.assert_not_awaited()
    assert client.post(url, headers={"X-ExamDesk-Action": "sync"}).status_code == 502
    run = session.scalars(select(CrawlRun)).one()
    assert run.status == "FAILED" and run.fetched_count == 0 and "未发现" in run.error_message
    assert session.get(SourceRegistry, run.source_id).health_status == "DEGRADED"
