import asyncio
from datetime import datetime, timedelta
from io import BytesIO
from urllib.parse import urljoin

import httpx
import pytest
from sqlalchemy import select
from openpyxl import Workbook

from app.crawlers.notice_tables import parse_notice_tables
from app.crawlers.job_tables import identity
from app.crawlers.registry import create_adapter
from app.db.models import Position, SourceRegistry
from app.services.ingestion import run_source
from app.crawlers.campus_soe import CAMPUS, _category
from app.crawlers.current_tables import parse_current_book
from app.crawlers.official_jobs import BEIJING, FEEDS, _rolling_window
from app.domain.enums import RecruitmentType


def workbook(rows, merges=()):
    stream = BytesIO()
    book = Workbook()
    for row in rows:
        book.active.append(row)
    for span in merges:
        book.active.merge_cells(span)
    book.save(stream)
    return stream.getvalue()


def test_same_month_teacher_window_and_review_deadline():
    for text, day, hour in [
        ("报名时间：2026年12月21日08:00-25日17:30。", 25, 17),
        ("报名、照片上传，以及修改和补充信息：2026年12月21日9:00-12月24日16:00；"
         "资格初审：2026年12月21日9:00-12月25日17:00；", 24, 16),
    ]:
        start, end = _rolling_window(text, None)
        assert start.day == 21 and start.month == 12
        assert end.day == day and end.hour == hour and end.tzinfo == BEIJING


def test_teachers_vertical_merge_has_bounds():
    data = workbook([
        ["岗位代码", "单位名称", "岗位名称", "招聘人数", "招聘条件", None, None],
        [None, None, None, None, "学历学位要求", "专业要求", "资格条件"],
        ["01", "某中学", "语文教师", 1, "硕士及以上", "汉语言文学", "教师资格证"],
        ["02", "某中学", "数学教师", 3, None, "数学", None],
        ["03", "某中学", "英语教师", 1, None, "外语", None],
        ["合计", None, None, 5],
    ], ["E3:E4", "G3:G4"])
    jobs = parse_current_book("sheyang_teachers", data, "射阳县公开招聘教师公告", "江苏省盐城市", False)
    assert [p.education for p in jobs] == ["硕士及以上", "硕士及以上", None]
    assert jobs[1].other_requirements == "教师资格证"
    assert jobs[1].majors_raw == "数学"
    assert sum(p.headcount for p in jobs) == 5


def test_mixed_table_never_assigns_unknown_employers():
    data = workbook([
        ["主管部门（企业）名称", "单位（岗位）名称", "单位（岗位）代码", "岗位类别", "经费类型", "招聘人数"],
        ["市水利局", "水文中心", "001", "专业技术类", "全额拨款", 2],
        ["某集团有限公司", "某研究有限公司-算法工程师", "002", None, None, 1],
        ["其他", "不明单位", "003", None, None, 5],
    ])
    def jobs(key):
        return parse_current_book(key, data, "博士招聘", "江苏省盐城市", False)
    assert [j.position_code for j in jobs("yancheng_doctors")] == ["001"]
    assert [(j.employer_name, j.title) for j in jobs("yancheng_companies")] == [("某研究有限公司", "算法工程师")]


def test_new_soe_affiliations_still_require_correct_portal_tag():
    assert _category({"dwxzdm":"31"}, "哈尔滨电机厂（镇江）有限责任公司") == RecruitmentType.SOE_CENTRAL
    assert _category({"dwxzdm":"31"}, "杭州地铁运营有限公司") == RecruitmentType.SOE_LOCAL
    assert _category({"dwxzdm":"39"}, "杭州地铁运营有限公司") is None


def test_fujian_headcount_scope_and_nested_header():
    table = """<table>
        <tr><td>招聘岗位</td><td>招聘人数</td><td>学历、学位要求</td><td>专业要求</td></tr>
        <tr><td rowspan="2">教师</td><td rowspan="2">5</td><td>博士</td><td rowspan="2">体育</td></tr>
        <tr><td>本科及以上</td></tr></table>"""
    job, = parse_notice_tables([table], "甲大学2027年高层次教学科研人员招聘方案")
    assert job.employer_name == "甲大学"
    assert job.headcount == 5 and job.education == "博士 或 本科及以上"
    table = """<table><tr><th rowspan="2">岗位名称</th><th rowspan="2">招收人数</th>
        <th colspan="2">条件要求</th></tr>
        <tr><th>专业要求</th><th>学位要求</th></tr>
        <tr><td>医师</td><td>2</td><td>内科学</td><td>博士</td></tr></table>"""
    job, = parse_notice_tables([table], "2026年甲医院公开招聘博士学位人员方案")
    assert job.degree == "博士" and job.majors_raw == "内科学"


def test_fujian_shared_department_number_distinct_majors():
    table = """<table><tr><td>序号</td><td>招聘岗位</td><td>需求学科专业</td><td>招聘人数</td></tr>
        <tr><td rowspan="2">5</td><td rowspan="2">教师</td><td>数学</td><td>2</td></tr>
        <tr><td>物理</td><td>3</td></tr></table>"""
    jobs = parse_notice_tables([table], "2027年甲学院公开招聘博士高层次人才方案")
    assert len({p.source_position_id for p in jobs}) == 2
    assert sum(j.headcount for j in jobs) == 5


def test_mixed_notice_does_not_trigger_open_alerts(session, settings, client, public_site):
    pages, _ = public_site
    key = "yancheng_companies"
    index = FEEDS[key].index
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds":0}
    future = datetime.now(BEIJING).year + 1
    title = f"江苏省盐城市{future}年公开招聘博士研究生公告"
    pages[index] = f'<script type="text/xml"><![CDATA[<a href="/article">{title}</a>]]></script>'
    pages[urljoin(index,"/article")] = f"""<p>2025年11月12日9:00开始报名，开考即停止该岗位报名。
        未开考的岗位，报名有效期截至{future}年1月15日16:00。</p><a href="/table.xlsx">岗位表</a>"""
    pages[urljoin(index,"/table.xlsx")] = workbook([
        ["主管部门（企业）名称", "单位（岗位）名称", "单位（岗位）代码", "招聘人数"],
        ["某集团有限公司", "甲科技有限公司-技术员", "01", 3],
    ])
    assert asyncio.run(run_source(session,settings,key))["positions"] == 1
    pos = session.scalar(select(Position))
    assert pos.batch.status == "UNKNOWN" and pos.batch.application_end_at is None
    assert "停止报名" in pos.other_requirements
    assert client.get("/api/positions?statuses=OPEN").json()["total"] == 0


@pytest.mark.parametrize(("key","title"), [
    ("sheyang_health_2027","江苏省射阳县卫生健康委员会直属事业单位2028年第二批公开招聘工作人员公告"),
    ("zengcheng_institution_2027","广州市增城区事业单位公开招聘2028年应届毕业生公告"),
    ("tibet_central_2026","2028年中央企业面向西藏籍高校毕业生专项招聘公告"),
    ("ganyu_soe_2026","连云港市赣榆农业发展集团有限公司及下属子公司2028年公开招聘工作人员公告"),
    ("yancheng_soe_2026","江苏省盐城市2028年国有企业引进优秀青年人才公告"),
    ("yancheng_transport_2026","盐城市交通投资建设控股集团有限公司2028年公开招聘公告"),
])
def test_rolling_preserves_old_url_and_finds_new_batch(key, title, public_site):
    pages, _ = public_site
    feed = FEEDS[key]
    pages[feed.index] = (f'<a href="/new">{title}</a><a href="/result">{title}面试成绩</a>'
                         f'<a href="{feed.seed}">{title}</a><a href="https://invalid.example">{title}</a>')

    async def discover():
        async with httpx.AsyncClient() as client:
            adapter = create_adapter(key,client)
            adapter.interval = 0
            return await adapter.discover()
    items = asyncio.run(discover())
    assert [str(a.url) for a in items] == [urljoin(feed.index,"/new"),feed.seed]
    assert items[-1].source_item_id == identity(feed.seed)


def test_board_pages_defend_against_bad_categories_and_unbounded_dates(public_site,session,settings):
    pages, _ = public_site
    key = "cuhk_soe"
    url = CAMPUS[key].index
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds":0}
    today = datetime.now(BEIJING).date()
    def card(i,org,days=4,kind="全职"):
        return f"""<li><div class="sousuo_list_com">{org}</div>
          <div class="sousuo_list_xx"><a href="/job/view/id/{i}">财务管理</a>
          <div class="mt10 mb10">广东省 - 广州市｜{kind}｜硕士</div></div>
          发布时间：{today} 结束时间：{today+timedelta(days=days)}</li>"""

    org = "广州开发区投资集团有限公司"
    more = "/job/search?domain=careercuhk&page=2"
    pages[url] = card(1,org)+card(2,"未核实企业")+card(3,org,-1)+f'<a href="{more}">下一页</a>'
    pages[urljoin(url,more)] = card(1,org)+card(4,"五矿期货")+card(5,org,2000)+card(6,org,5,"实习")
    assert asyncio.run(run_source(session,settings,key))["positions"] == 2
    assert asyncio.run(run_source(session,settings,key))["new"] == 0
    jobs = session.scalars(select(Position)).all()
    assert {j.batch.recruitment_type for j in jobs} == {"SOE_LOCAL","SOE_CENTRAL"}
    assert all(j.locations[0].city_name == "广州市" for j in jobs)


def test_search_board_only_counts_explicit_positions(monkeypatch,session,settings):
    now = datetime.now(BEIJING).date()
    key = "zjgsu_soe"
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds":0}
    row = dict(zpxxid="12345", zwmcs="法务,信息技术", zws=2, xqrs=9, xxlb="zpxx",
               xzyj="31",xzyjmc="国有企业",dwmc="杭州地铁运营有限公司", fbrq=str(now),
               zpjzrq=str(now+timedelta(days=6)),zpzt="社会招聘")
    def handle(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.path.endswith("zpxx/zpxx"):
            return httpx.Response(200,text='<select name="xzyj"></select><script>"/zpxx/search/"</script>')
        assert req.url.path == "/career/zpxx/search/zpxx/1/50" and req.content == b"xzyj=31"
        return httpx.Response(200,json={"code":200,"data":{"pageNum":1,"pages":1,"list":[row,
            row | {"zpxxid":"234","zwmcs":"校招"},
            row | {"zpxxid":"23","dwmc":"未核实企业"},
            row | {"zpxxid":"../invalid","zwmcs":"采购,审计"}]}})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx,"AsyncClient",lambda **kw: original(transport=httpx.MockTransport(handle),**kw))
    result = asyncio.run(run_source(session,settings,key))
    assert result["positions"] == 2
    assert result["changed"] == 0
    repeated = asyncio.run(run_source(session, settings, key))
    assert repeated["new"] == repeated["changed"] == 0
    jobs = session.scalars(select(Position)).all()
    assert {job.title for job in jobs} == {"法务","信息技术"}
    assert all(job.headcount is None and job.batch.source_url.endswith("view/zpxx/12345") for job in jobs)


def test_health_notice_skips_previous_year_workbook(session, settings, public_site):
    pages, requests = public_site
    key = "yancheng_health"
    index = FEEDS[key].index
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds": 0}
    year = datetime.now(BEIJING).year + 1
    title = f"盐城市卫生健康委员会直属事业单位{year}年公开招聘专业技术人员公告"
    pages[index] = f'<a href="/new">{title}</a>'
    pages[urljoin(index, "/new")] = f"""
        <p>报名时间：{year}年1月15日9:00至{year}年1月21日16:00。</p>
        <a href="/old.xlsx">{year - 1}年招聘岗位表</a>
        <a href="/current.xlsx">{year}年招聘岗位表</a>"""
    pages[urljoin(index, "/current.xlsx")] = workbook([
        ["单位（岗位）代码", "单位（岗位）名称", "岗位类别", "招聘人数"],
        ["012", "市人民医院 内科医师", "专业技术", 2],
    ])
    assert asyncio.run(run_source(session, settings, key))["positions"] == 1
    assert urljoin(index, "/old.xlsx") not in requests
    job = session.scalar(select(Position))
    assert job.title == "内科医师" and job.employer_name == "市人民医院"
    assert job.batch.status == "UPCOMING"
