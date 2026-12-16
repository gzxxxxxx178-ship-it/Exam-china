import asyncio
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import AsyncMock

import httpx
import pytest
import xlwt
from openpyxl import Workbook
from sqlalchemy import select

from app.crawlers.base import SourceAccessBlockedError
from app.crawlers.job_tables import parse_book, parse_chengtong
from app.crawlers.official_jobs import FEEDS, OfficialJobs, _window
from app.db.models import CrawlRun, Position, RawDocument, RecruitmentBatch, Revision, SourceRegistry
from app.services.collection import collect_due
from app.services.ingestion import run_source


def excel(*rows, legacy=False):
    stream = BytesIO()
    if legacy:
        book = xlwt.Workbook()
        sheet = book.add_sheet("普通职位")
        for row_index, row in enumerate(rows):
            for col, value in enumerate(row):
                sheet.write(row_index, col, value)
    else:
        book = Workbook()
        for row in rows:
            book.active.append(row)
    book.save(stream)
    return stream.getvalue()


def test_beijing_xls_code_and_line_breaks():
    data = excel(
        ["年度计划表"],
        ["职位\n代码", "单位名称", "职位\n名称", "招考人数", "专业要求", "基层工作经历最低年限"],
        ["001", "某局", "财务岗", 3, "会计学", "2027应届毕业生"], legacy=True,
    )
    job, = parse_book("beijing_exam", data, "北京市", "简章")
    assert (job.position_code, job.headcount, job.majors_raw) == ("001", 3, "会计学")
    assert not job.work_experience and "应届毕业生" in job.other_requirements


@pytest.mark.parametrize("key, title, agency, subjects, values, expected", [
    ("henan_exam_2026", "河南省2026年度统一考试录用公务员公告", "招录机关（单位）",
     ["专业"], ["会计学"], "会计学"),
    ("hubei_exam_2026", "湖北省2026年度省市县乡考试录用公务员招考职位表", "招录机关",
     ["研究生专业", "本科专业"], ["数学", "统计学"], "研究生专业：数学\n本科专业：统计学"),
])
def test_provincial_notice(public_site, session, settings, key, title, agency, subjects, values, expected):
    pages, requests = public_site
    source = session.scalar(select(SourceRegistry).filter_by(key=key))
    source.crawl_policy = {"min_interval_seconds": 0}
    home = FEEDS[key].index
    pages[home] = (
        f'<meta name="ArticleTitle" content="{title}">'
        '<a href="plan.xlsx">公务员招考职位表</a>'
    )
    pages[home.rsplit("/", 1)[0] + "/plan.xlsx"] = excel(
        [agency, "招录职位", "职位代码", "招录数量", "学历", *subjects],
        ["某局", "会计", "01020304050607089", 2, "本科", *values],
    )
    assert asyncio.run(run_source(session, settings, key))["positions"] == 1
    assert requests.count(home) == 1
    job = session.scalars(select(Position)).one()
    assert job.position_code == "01020304050607089" and job.majors_raw == expected
    assert job.locations[0].province_name == FEEDS[key].region
    assert job.batch.year == 2026 and job.listing_url == home


def test_shijiazhuang_grouped_headers():
    header = ["单位名称", "部门/子公司（分公司）", "岗位名称", "岗位序列号", "需求人数", "报名条件"]
    sub = [None] * 5 + ["专业要求", "学历要求"]
    data = excel(
        header, sub, ["甲公司", "子公司", "财务", "A01", 3, "会计", "本科"],
        [None, None, "研发", "A02", 1, "数学", "硕士"],
        ["招聘岗位信息表"], header, sub, ["乙公司", "总部", "管理", "B01", 2, "不限", "本科"],
    )
    jobs = parse_book("shijiazhuang_soe", data, "河北省石家庄市", "定向招聘岗位表")
    assert [p.employer_name for p in jobs] == ["甲公司", "甲公司", "乙公司"]
    assert jobs[1].department == "子公司" and jobs[1].education == "硕士"
    assert jobs[1].majors_raw == "数学" and "定向招聘" in jobs[1].other_requirements


def test_chengtong_sections_and_unknown_headcount():
    text = ("三、岗位职责与任职资格\n（一）规划岗\n岗位职责：负责规划\n任职资格：硕士及以上学历，经济相关专业；"
            "（二）财务岗\n岗位职责：负责核算\n任职资格：本科及以上学历\n四、招聘程序\n五、其他")
    first, second = parse_chengtong(text, "总部")
    assert first.headcount is None and first.majors_raw == "经济相关专业"
    assert first.title == "规划岗" and second.description == "负责核算"
    with pytest.raises(ValueError):
        parse_chengtong("只展示企业简介", "总部")


@pytest.mark.parametrize("text, expected", [
    ("提交报考申请。报考者可于2026年11月12日9:00至11月18日18:00", (12, 9, 18, 18)),
    ("网上报名时间：2026年1月29日9:00至2月4日17:00", (29, 9, 4, 17)),
    ("报名时间：2026年5月13日—5月27日17:00", (13, 0, 27, 17)),
    ("报名时间 即日起至2026年12月29日", (2, 0, 29, 23)),
    ("报名时间：2026年12月17日至2026年12月23日，工作日上午9:30-11:30，下午14:00-17:00。", (17, 9, 23, 17)),
])
def test_window(text, expected):
    start, end = _window(text, datetime(2026, 12, 2, tzinfo=UTC))
    assert (start.day, start.hour, end.day, end.hour) == expected
    assert end.utcoffset() == timedelta(hours=8)


def test_window_no_invented_dates():
    assert _window("发布时间：2026年12月22日", None) == (None, None)
    start, end = _window("报名截止时间：2026年12月31日", None)
    assert start is None and end.day == 31
    with pytest.raises(ValueError):
        _window("报名时间：2026年12月15日至12月12日", None)


def test_hunan_discovery_updates_and_preserves_favorite(public_site, session, settings, client):
    pages, requests = public_site
    key = "hunan_exam"
    source = session.scalar(select(SourceRegistry).filter_by(key=key))
    source.crawl_policy = {"min_interval_seconds": 0}
    session.commit()
    home = FEEDS[key].index
    pages[home] = '<a href="/topic/1/" title="湖南省2027年考试录用公务员"></a>' * 2
    pages[home+"topic/1/"] = (
        '<p>网上报名时间：2027年1月29日9:00至2月4日17:00</p>'
        '<li>专业指导目录<a href="https://img.hxw.gov.cn/other.xlsx">下载</a></li>'
        '<li>公务员招录职位表<a href="https://img.hxw.gov.cn/jobs.xlsx">点击下载</a></li>'
    )
    attachment = "https://img.hxw.gov.cn/jobs.xlsx"
    header = ["考区", "单位名称", "职位名称", "招录人数", "最低学历要求", "专业要求"]
    row = ["长沙", "某局", "技术岗", 2, "本科", "电子信息"]
    pages[attachment] = excel(header, row)

    def run(dry=False):
        return asyncio.run(run_source(session, settings, key, dry_run=dry))

    assert run(True)["positions"] == 1
    assert not list(settings.raw_data_path.rglob("*.json"))
    assert session.scalar(select(CrawlRun)) is None and session.scalar(select(Position)) is None
    assert run()["new"] == 1
    job = session.scalars(select(Position)).one()
    assert job.locations[0].province_name == "湖南省" and job.locations[0].city_name is None
    assert "考区：长沙" in job.other_requirements
    job.is_favorite = True
    session.commit()
    assert run()["changed"] == 0
    assert len(session.scalars(select(RawDocument)).all()) == 1
    pages[attachment] = excel(header, [*row[:3], 4, *row[4:]])
    assert run()["changed"] == 1
    assert job.is_favorite and job.headcount == 4
    assert session.scalars(select(Revision)).one().revision_no == 1
    assert requests.count(attachment) == 4
    assert client.get("/api/positions?categories=CIVIL_SERVICE_PROVINCE&major=电子").json()["total"] == 1
    assert client.get("/api/events/calendar").json()[0]["start_at"] == "2027-01-29T01:00:00Z"
    coverage = client.get("/api/sources/coverage").json()
    info = next(s for s in coverage if s["key"] == key)
    assert info["position_count"] == 1 and info["interval_minutes"] == 1440
    pages[attachment] = excel(header, row, row)
    with pytest.raises(ValueError, match="重复"):
        run()
    assert session.scalars(select(Position)).one().headcount == 4


def test_multiple_files_in_one_notice_and_due_interval(public_site, settings, session, session_factory):
    pages, requests = public_site
    key = "shijiazhuang_soe"
    for source in session.scalars(select(SourceRegistry)):
        source.enabled = source.key == key
        source.crawl_policy = {"min_interval_seconds": 0, "max_items": 1}
    session.commit()
    home = FEEDS[key].index
    pages[home] = '<a href="post">石家庄市市属国有企业公开招聘公告</a>'
    pages[home+"post"] = (
        '<meta name="PubDate" content="2026-05-13"><a href="one.xlsx?sid=1">岗位信息表</a>'
        '<a href="two.xlsx">定向岗位信息表</a><a href="form.docx">申请表</a>'
    )
    header = ["单位名称", "岗位名称", "岗位序列号", "需求人数"]
    pages[home+"one.xlsx?sid=1"] = excel(header, ["甲", "财务", "A", 1])
    pages[home+"two.xlsx"] = excel(header, ["乙", "技术", "B", 2])
    result, = collect_due(session_factory, settings)
    assert result["positions"] == 2 and result["new"] == 1
    batch = session.scalars(select(RecruitmentBatch)).one()
    assert {p.position_code for p in batch.positions} == {"A", "B"}
    assert all(p.locations[0].city_name == "石家庄市" for p in batch.positions)
    assert collect_due(session_factory, settings) == []
    assert requests.count(home) == 1


def test_institution_partial_success(public_site, session, settings):
    pages, _ = public_site
    key = "beijing_institution"
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds": 0}
    home = FEEDS[key].index
    pages[home] = ('<a href="a">甲单位公开招聘公告</a><a href="b">乙单位公开招聘公告</a>'
                   '<a href="c">丙单位公开招聘拟聘名单公告</a><a href="d">丁单位公开招聘公告</a>')
    pages[home+"d"] = '<a href="broken.xlsx">招聘岗位表</a>'
    pages[home+"broken.xlsx"] = b"PK-broken"
    pages[home+"a"] = '<a href="form.xlsx">应聘登记表</a>'
    pages[home+"b"] = '<meta name="PubDate" content="2026-11-01"><a href="jobs.xlsx">岗位公开招聘计划表</a>'
    pages[home+"jobs.xlsx"] = excel(
        ["序号", "单位名称", "招聘岗位", "招聘人数", "招聘范围"],
        [1, "乙单位", "管理岗", 1, "应届毕业生"], [2, "乙单位", "管理岗", 2, "社会人员"],
    )
    result = asyncio.run(run_source(session, settings, key))
    assert result["skipped"] == 2 and result["positions"] == 2
    assert session.scalars(select(RecruitmentBatch)).one().year == 2026
    assert session.scalars(select(CrawlRun)).one().error_type == "PartialImport"


@pytest.mark.parametrize("status", [403, 412, 429, 302, "User-agent: *\nDisallow: /"])
def test_access_controls_pause_source(public_site, session, settings, status):
    pages, requests = public_site
    key = "hunan_exam"
    home = FEEDS[key].index
    pages[home + "robots.txt"] = status
    with pytest.raises(SourceAccessBlockedError):
        asyncio.run(run_source(session, settings, key))
    assert session.scalar(select(SourceRegistry).filter_by(key=key)).health_status == "PAUSED"
    assert session.scalars(select(CrawlRun)).one().status == "SKIPPED"
    with pytest.raises(SourceAccessBlockedError):
        asyncio.run(run_source(session, settings, key))
    assert requests == [home + "robots.txt"]


def test_attachment_host_and_size(public_site):
    pages, requests = public_site
    home = FEEDS["hunan_exam"].index
    pages[home] = "too long"

    async def check():
        async with httpx.AsyncClient() as client:
            adapter = OfficialJobs(client, "hunan_exam")
            adapter.interval = 0
            for url in ["https://www.hxw.gov.cn.example.org/a", "http://localhost/a", "file:///example"]:
                with pytest.raises(ValueError, match="官网"):
                    await adapter._read(url, 10)
            assert not requests
            with pytest.raises(ValueError, match="大小"):
                await adapter._read(home, 4)

    asyncio.run(check())


def test_schedule_isolates_failures_and_skips_recent_or_paused(session_factory, session, settings, monkeypatch):
    sources = {s.key: s for s in session.scalars(select(SourceRegistry))}
    assert all(sources[k].base_url == feed.index for k, feed in FEEDS.items())
    for key in sources.keys() - {"beijing_exam", "hunan_exam", "beijing_institution", "shijiazhuang_soe"}:
        sources[key].enabled = False
    sources["chengtong_hq"].enabled = False
    sources["shijiazhuang_soe"].health_status = "PAUSED"
    session.add(CrawlRun(source_id=sources["hunan_exam"].id, started_at=datetime.now(UTC), status="FAILED"))
    session.commit()
    mock = AsyncMock(side_effect=[ValueError("单个来源异常"), {"positions": 2}])
    monkeypatch.setattr("app.services.collection.run_source", mock)
    results = collect_due(session_factory, settings)
    assert results == [{"source": "beijing_exam", "error": "单个来源异常"}, {"positions": 2}]
    assert [call.args[2] for call in mock.await_args_list] == ["beijing_exam", "beijing_institution"]
