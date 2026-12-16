import asyncio
from datetime import UTC, datetime, timedelta
from io import BytesIO
from urllib.parse import urljoin
from zipfile import ZipFile

import pytest
from openpyxl import Workbook
from sqlalchemy import select

from app.crawlers.current_tables import parse_current_book, parse_shanghai_text
from app.crawlers.notice_tables import parse_notice_tables
from app.crawlers.official_jobs import BEIJING, FEEDS, _accepting, _rolling_window
from app.db.models import Position, RecruitmentBatch, SourceRegistry
from app.domain.enums import RecruitmentStatus
from app.domain.status import effective_status
from app.services.ingestion import run_source


def excel(*rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def word(body):
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("word/document.xml", f"<document><body>{body}</body></document>")
    return stream.getvalue()


def run(session, settings, key):
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds": 0}
    return asyncio.run(run_source(session, settings, key))


def test_xml_listing_rolling_and_idempotent(session, settings, public_site, client):
    pages, requests = public_site
    key = "jiangsu_hiring"
    home = FEEDS[key].index
    root = urljoin(home, "/art/")
    now = datetime.now(BEIJING)
    published = now.strftime("%Y-%m-%d")
    start = (now + timedelta(days=3)).strftime("%Y年%m月%d日")
    end = (now + timedelta(days=8)).strftime("%Y年%m月%d日")
    pages[home] = """<script type="text/xml"><record><![CDATA[
      <a href="/art/1">甲大学公开招聘公告2026-11-30</a>
      <a href="/art/2">乙学院公开招聘公告</a>
      <a href="/art/3">乙学院招聘面试公告</a>
      <a href="https://other.test/art/4">丙大学公开招聘公告</a>
    ]]></record></script>"""
    pages[root+"1"] = (f'<meta name="PubDate" content="{published}">报名、照片上传：{start}9∶00－{end}16∶00'
                       '<a href="positions.xlsx">招聘岗位表</a>')
    pages[root+"2"] = '报名时间：2001年1月1日至2001年1月8日<a href="old.xlsx">招聘岗位表</a>'
    pages[root+"positions.xlsx"] = excel(["编号", "岗位名称", "人数", "专业要求"],
                                           ["01", "教学岗", 3, "数学"], ["", "总计", 3])
    result = run(session, settings, key)
    assert result["positions"] == result["new"] == 1 and result["skipped"] == 0
    assert root+"old.xlsx" not in requests and root+"3" not in requests
    assert run(session, settings, key)["new"] == 0
    job = session.scalars(select(Position)).one()
    assert job.headcount == 3 and job.position_code == "01"
    assert job.batch.status == RecruitmentStatus.UPCOMING
    coverage = next(x for x in client.get("/api/sources/coverage").json() if x["key"] == key)
    assert (coverage["open_count"], coverage["upcoming_count"]) == (0, 1)
    # A new link on the same column needs no new seed or configuration.
    pages[home] = '<a href="/art/5">丙大学公开招聘公告</a>'
    pages[root+"5"] = (f'<meta name="PubDate" content="{published}">报名时间自公告发布之日起至{end}'
                       '<a href="positions.xlsx">招聘岗位表</a>')
    assert run(session, settings, key)["new"] == 1
    assert client.get("/api/positions?statuses=OPEN").json()["total"] == 1
    assert client.get("/api/positions?statuses=UPCOMING").json()["total"] == 1


def test_deadline_word_table_and_repeated_headers(session, settings, public_site, client):
    pages, _ = public_site
    key = "chongqing_soe"
    home = FEEDS[key].index
    now = datetime.now(BEIJING)
    end = (now + timedelta(days=5)).strftime("%Y年%m月%d日")
    pages[home] = '<a href="n">某集团有限公司公开招聘公告</a>'
    pages[urljoin(home, "n")] = (
        f'<meta name="PubDate" content="{now:%Y-%m-%d}">报名方式：网上报名。报名截止时间为{end}17时。'
        """<script>var file='<a href="./P123.docx">招聘岗位汇总表</a>'</script>"""
    )
    header = ('<tr><tc><t>公司</t></tc><tc><tcPr><gridSpan val="2"/></tcPr><t>招聘岗位</t></tc></tr>'
              '<tr><tc/><tc><t>岗位名称</t></tc><tc><t>人数</t></tc></tr>')
    body = ''.join(f'{header}<tr><tc><t>{unit}</t></tc><tc><t>工程师</t></tc><tc><t>2</t></tc></tr>'
                   for unit in ["甲公司", "乙公司"])
    pages[urljoin(home, "P123.docx")] = word(f'<tbl>{body}</tbl>')
    assert run(session, settings, key)["positions"] == 2
    batch = session.scalars(select(RecruitmentBatch)).one()
    assert batch.application_start_at is None and batch.application_end_at.astimezone(BEIJING).hour == 17
    assert all("推定" in job.other_requirements for job in batch.positions)
    assert client.get("/api/positions?statuses=OPEN").json()["total"] == 2
    batch.application_end_at = datetime.now(UTC) - timedelta(seconds=10)
    session.commit()
    coverage = next(x for x in client.get("/api/sources/coverage").json() if x["key"] == key)
    assert coverage["position_count"] == 2 and not coverage["open_count"]
    assert client.get("/api/positions?statuses=CLOSED").json()["total"] == 2


def test_window_wrap_and_deadline_guard():
    now = datetime(2026, 12, 10, tzinfo=BEIJING)
    start, end = _rolling_window("报名、照片上传：12月28日9∶00－1月3日16∶00；缴费至1月4日", now)
    assert (start.year, end.year, end.hour) == (2026, 2027, 16)
    assert effective_status(RecruitmentStatus.UNKNOWN, start, end, now) == RecruitmentStatus.UPCOMING
    assert _rolling_window("报名方式：网上报名；取得学位截止时间为2027年1月1日", now) == (None, None)
    assert not _accepting("报名截止时间为2027年1月1日", now, end, now)
    assert not _accepting("尚未开放报名，请勿投递", now, end, now)
    assert not _accepting("请投递", None, end, now)
    assert _rolling_window("应聘者请于2026年12月21日17:30前登录报名系统", now)[1].minute == 30
    start, end = _rolling_window("报名时间：2026年12月17日（周四）9:00至2026年12月23日（周三）17:00。", now)
    assert (start.hour, end.hour) == (9, 17)
    start, end = _rolling_window("报名时间：2026年12月15日—21日16:00。", now)
    assert (start.day, end.day, end.hour) == (15, 21, 16)


def test_teacher_merged_major_columns():
    data = excel(
        ["单位名称", "岗位代码", "招聘岗位", "招聘人数", "专业要求及代码", "", "其他要求"],
        ["", "", "", "", "研究生", "本科", ""],
        ["甲中学", "1-1", "语文教师", 3, "汉语言", "文学", "持教师证"],
        ["", "1-2", "化学教师", 2, "化学", "化学", ""],
    )
    jobs = parse_current_book("liwan_teachers", data, "教育局教师招聘公告", "广州市", False)
    assert len(jobs) == 2 and jobs[1].employer_name == "甲中学"
    assert jobs[0].majors_raw == "研究生：汉语言\n本科：文学"
    assert jobs[0].other_requirements == "持教师证"


def test_bounded_text_and_unsafe_word():
    jobs = parse_shanghai_text("在职1000人。一、招聘单位、岗位及人数文博宣传（专技岗位），1名展览设计，2名二、招聘条件",
                               "上海市历史博物馆（上海革命历史博物馆）公开招聘公告")
    assert [job.headcount for job in jobs] == [1, 2]
    assert jobs[0].employer_name == "上海市历史博物馆（上海革命历史博物馆）"
    job, = parse_shanghai_text("一、招聘岗位及职数本次招聘岗位：总会计师1-2名，均属事业编制。二、招聘条件",
                               "甲医院发展中心2026年度公开招聘工作人员公告")
    assert job.employer_name == "甲医院发展中心" and job.headcount is None
    assert "1-2人" in job.other_requirements
    assert not parse_shanghai_text("目前共有教师100名", "甲大学公开招聘公告")
    with pytest.raises(ValueError, match="Word"):
        parse_current_book("chongqing_soe", word("<!DOCTYPE a><p/>"), "甲公司招聘公告", "重庆市", True)


def test_fujian_repeated_serial_and_totals():
    table = """<table><tr><td>序号</td><td>部门</td><td>岗位</td><td>招收人数</td><td>学科专业</td></tr>
    <tr><td rowspan="2">1</td><td rowspan="2">研修部</td><td>教师甲</td><td>2</td><td>数学</td></tr>
    <tr><td>教师乙</td><td>3</td><td>物理</td></tr>
    <tr><td></td><td></td><td>合计</td><td>5</td><td></td></tr></table>"""
    jobs = parse_notice_tables([table], "2026年甲学院公开招聘方案")
    assert len({j.source_position_id for j in jobs}) == 2
