from datetime import UTC, datetime

import pytest
import xlwt
from sqlalchemy import select

from app.config import get_settings
from app.db.models import Organization, Position, RawDocument, RecruitmentBatch, SourceRegistry
from app.domain.enums import LocationPrecision, RecruitmentStatus, RecruitmentType
from app.importers.national_exam_positions import import_national_exam_positions, parse_location
from app.main import app


def test_parse_province_city_county_location() -> None:
    location = parse_location("山东省济南市历下区")
    assert location.province_name == "山东省"
    assert location.province_code == "370000"
    assert location.city_name == "济南市"
    assert location.precision == LocationPrecision.COUNTY


def test_parse_municipality_location() -> None:
    location = parse_location("北京市西城区")
    assert location.province_name == "北京市"
    assert location.city_name == "北京市"
    assert location.precision == LocationPrecision.COUNTY


def test_parse_nationwide_location() -> None:
    location = parse_location("全国")
    assert location.province_name is None
    assert location.precision == LocationPrecision.NATIONWIDE


def test_parse_direct_administered_county_location() -> None:
    location = parse_location("海南省陵水黎族自治县")
    assert location.province_name == "海南省"
    assert location.city_name == "陵水黎族自治县"
    assert location.precision == LocationPrecision.COUNTY


def write_xls(path, title=""):
    workbook = xlwt.Workbook()
    sheet = workbook.add_sheet("机关")
    sheet.write(0, 0, title)
    headers = ["部门代码", "部门名称", "用人司局", "招考职位", "职位代码", "招考人数", "专业", "学历", "工作地点", "备注"]
    values = ["001", "某局", "信息中心", "科员", "00123", 2, "计算机", "本科", "山东省济南市", "2025年度毕业生"]
    for col, (header, value) in enumerate(zip(headers, values, strict=True)):
        sheet.write(1, col, header)
        sheet.write(2, col, value)
    workbook.save(str(path))


@pytest.fixture
def national_batches(session, settings):
    source = session.scalar(select(SourceRegistry).filter_by(key="national_civil_service"))
    org = Organization(canonical_name="国家公务员局", organization_type="GOVERNMENT")
    for year in (2026, 2027):
        session.add(RecruitmentBatch(
            source_id=source.id, organization=org, year=year, title=f"{year}年度国考",
            source_batch_id=f"national-civil-service-{year}",
            recruitment_type=RecruitmentType.CIVIL_SERVICE_NATIONAL,
            status=RecruitmentStatus.UNKNOWN,
            source_url="https://example.org/", content_hash="a" * 64,
            first_seen_at=datetime.now(UTC), last_seen_at=datetime.now(UTC),
        ))
    session.commit()


@pytest.mark.usefixtures("national_batches")
def test_web_import_year_selection(client, settings, session, tmp_path, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    path = tmp_path / "2027年国考.xls"
    write_xls(path)
    files = {"file": (path.name, path.read_bytes())}
    mismatch = client.post("/api/imports/preview", files=files, data={
        "options": '{"batch_source_id": "national-civil-service-2026"}',
    })
    assert mismatch.status_code == 422
    preview = client.post("/api/imports/preview", files=files).json()
    assert preview["samples"][0]["code"] == "00123"
    assert session.scalar(select(Position)) is None
    result = client.post("/api/imports/confirm", files=files, data={"token": preview["token"]})
    assert result.json()["inserted"] == 1
    assert session.scalars(select(Position)).one().batch.year == 2027


@pytest.mark.usefixtures("national_batches")
@pytest.mark.parametrize(("name", "title", "explicit", "year"), [
    ("招考简章.xls", "中央机关及其直属机构2027年度考试录用公务员招考简章", None, 2027),
    ("2026年招考简章.xls", "", None, 2026),
    ("2026-10-13下载.xls", "2027年度国考", None, 2027),
    ("无年份.xls", "", "national-civil-service-2027", 2027),
])
def test_year_selection(session, settings, tmp_path, name, title, explicit, year):
    path = tmp_path / name
    write_xls(path, title)
    target = session.scalar(select(RecruitmentBatch).filter_by(year=year))
    result = import_national_exam_positions(session, settings, path, batch_source_id=explicit)
    assert result["batch_source_id"] == f"national-civil-service-{year}"
    batch = session.scalars(select(Position)).one().batch
    assert batch is target and batch.year == year
    assert import_national_exam_positions(session, settings, path, batch_source_id=explicit)["unchanged"] == 1


@pytest.mark.usefixtures("national_batches")
@pytest.mark.parametrize(("name", "title", "explicit", "message"), [
    ("招考简章.xls", "", None, "--batch-source-id"),
    ("2027年.xls", "2026年度国考", None, "年度冲突"),
    ("2027年.xls", "", "national-civil-service-2026", "指定批次"),
    ("2028年.xls", "", None, "可用批次: national-civil-service-2027"),
])
def test_year_errors_before_any_write(session, settings, tmp_path, name, title, explicit, message):
    path = tmp_path / name
    write_xls(path, title)
    for dry_run in (True, False):
        with pytest.raises(ValueError, match=message):
            import_national_exam_positions(
                session, settings, path, batch_source_id=explicit, dry_run=dry_run
            )
    assert not settings.raw_data_path.exists()
    assert session.scalar(select(Position)) is None
    assert session.scalar(select(RawDocument)) is None


def test_conflicting_sheet_years(tmp_path):
    from app.importers.national_exam_positions import REQUIRED_COLUMNS, parse_workbook

    path = tmp_path / "招考简章.xls"
    workbook = xlwt.Workbook()
    for year in ("2026", "2027"):
        sheet = workbook.add_sheet(year)
        for column, name in enumerate(sorted(REQUIRED_COLUMNS)):
            sheet.write(0, column, name)
    workbook.save(str(path))
    with pytest.raises(ValueError, match="年度冲突"):
        parse_workbook(path)
