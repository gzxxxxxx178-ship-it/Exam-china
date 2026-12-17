import asyncio
from datetime import datetime
from io import BytesIO
from urllib.parse import urljoin

import pytest
from openpyxl import Workbook
from sqlalchemy import select

from app.crawlers.bulk_tables import LAYOUTS, parse_bulk_book
from app.crawlers.official_jobs import BEIJING, FEEDS, _window
from app.db.models import Position, RawDocument, SourceRegistry
from app.services.ingestion import run_source


def workbook(**sheets):
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def parse(key, rows, label="招聘岗位表"):
    return parse_bulk_book(key, workbook(岗位表=rows), FEEDS[key].region, label)


def prepare(session, key):
    source = session.scalar(select(SourceRegistry).filter_by(key=key))
    source.crawl_policy = {"min_interval_seconds": 0, "max_items": 3}
    session.commit()
    return FEEDS[key].index


def test_bulk_sources_match_registry(session, settings):
    assert {k for k, f in FEEDS.items() if f.bulk} == LAYOUTS.keys()
    for source in session.scalars(select(SourceRegistry).where(SourceRegistry.key.in_(LAYOUTS))):
        feed = FEEDS[source.key]
        assert source.enabled and source.category == feed.category
        assert source.base_url == feed.index and source.crawl_policy["min_interval_seconds"] >= 3
        assert feed.single_notice or feed.seed


def test_guangdong_multisheet_majors_and_scope():
    header = ["考区", "岗位代码", "招聘单位", "岗位职责任务", "聘用人数", "专业要求(本科)", "专业要求(研究生)"]
    data = workbook(
        岗位一=[header, ["广州", "001", "甲", "从事会计工作", 4, "会计", "金融"]],
        岗位二=[["专项岗位"], header, ["深圳", "002", "乙", "教学", 2, "数学"]],
    )
    jobs = parse_bulk_book("guangdong_institution_2026", data, "广东省", "岗位表")
    assert [p.position_code for p in jobs] == ["001", "002"]
    assert sum(p.headcount for p in jobs) == 6
    assert jobs[0].majors_raw == "专业要求(本科)：会计\n专业要求(研究生)：金融"
    assert jobs[0].work_locations[0].raw_text == "广东省（招录范围）"
    assert "考区：广州" in jobs[0].other_requirements


def test_jilin_two_attachments_reimport_and_favorites(public_site, session, settings, client):
    pages, requests = public_site
    key = "jilin_soe"
    index = prepare(session, key)
    url = urljoin(index, "202612/notice.html")
    title = "吉林省国资委监管企业2026年度第二次集中招聘公告"
    pages[index] = f'<a href="{url}">{title}</a><a href="result">集中招聘成绩公告</a>'
    pages[url] = (
        f'<meta name="ArticleTitle" content="{title}">'
        '<p>报名时间：2026年7月13日9：00至7月17日16：00</p>'
        '<a href="a.xlsx">社会招聘岗位信息表</a>'
        '<a href="b.xlsx">毕业生岗位信息表</a>'
        '<a href="guide.xlsx">专业参考目录</a>'
    )
    rows = [
        ["序号", "招聘单位", "岗位名称", "岗位要求", "", "", "招聘\n人数", "工作地点"],
        ["", "", "", "专业", "学历", "其他要求"],
        [1, "甲", "工程师", "数学", "本科", "", 2, "长春市"],
    ]
    pages[urljoin(url, "a.xlsx")] = workbook(社会招聘=rows)
    pages[urljoin(url, "b.xlsx")] = workbook(高校毕业生=rows)

    def run():
        return asyncio.run(run_source(session, settings, key, max_items=1))

    assert run()["positions"] == 2
    first, second = session.scalars(select(Position)).all()
    assert first.source_position_id != second.source_position_id
    assert first.locations[0].city_name == "长春市"
    first.is_favorite = True
    session.commit()
    assert run()["changed"] == 0
    assert len(session.scalars(select(RawDocument)).all()) == 1
    rows[-1][-2] = 3
    pages[urljoin(url, "a.xlsx")] = workbook(社会招聘=rows)
    pages[urljoin(url, "b.xlsx")] = workbook(高校毕业生=rows)
    assert run()["changed"] == 1
    assert first.is_favorite and first.headcount == 3
    assert not any("guide" in u or "result" in u for u in requests)
    assert client.get("/api/positions?categories=SOE_LOCAL").json()["total"] == 2


@pytest.mark.parametrize("city,expected", [
    ("广东|广州", "广东省广州市"), ("四川|阿坝", "四川省阿坝藏族羌族自治州"),
    ("北京|北京|海淀", "北京市海淀"), ("全国", "全国"),
])
def test_central_special_program_preserves_actual_location_and_scope(city, expected):
    job, = parse("tibet_central_2026", [
        ["所属集团", "所属企业", "职位名称", "招聘人数", "工作城市（取到三级地区：省-市-区）", "中智招聘网-职位链接"],
        ["集团", "子公司", "财务", 5, city, "https://www.ciiczhaopin.com/position/detail?uuid=" + "1"*32],
    ])
    assert job.work_locations[0].raw_text == expected
    assert "西藏籍" in job.other_requirements and "集团" in job.other_requirements


def test_merged_columns_and_composite_identity():
    jobs = parse("jiangsu_institution", [
        ["招聘单位", "", "招聘岗位", "", "拟招聘人数"],
        ["名 称", "单位代码", "岗位名称", "岗位代码"],
        ["甲", "001", "会计", "01", 2],
        [None, None, "工程师", "02", 1],
        ["乙", "002", "会计", "01", 3],
    ])
    assert [j.employer_name for j in jobs] == ["甲", "甲", "乙"]
    assert len({j.source_position_id for j in jobs}) == 3


def test_three_levels_and_trailing_note():
    job, = parse("hanzhong_institution_2026", [
        ["单位名称", "岗位代码", "岗位简称", "招聘资格条件", "", "", "", ""],
        ["", "", "", "招聘计划", "学历层次", "专业及代码", "", ""],
        ["", "", "", "", "", "大专", "本科", "研究生"],
        ["学院", "002", "教师", 3, "本科及以上", None, "英语", "翻译"],
        ["备注：岗位条件以公告为准"],
    ])
    assert job.majors_raw == "本科：英语\n研究生：翻译"


def test_subject_matrix_does_not_count_empty_cells_or_people_as_jobs():
    jobs = parse("nanjing_institution_2026", [
        ["招聘单位", "招聘岗位", "", "", "政策咨询电话"],
        ["", "高中语文", "高中数学", "高中英语"],
        ["一中", 2, None, 1, "1234"],
        ["二中", 0, 3, None, "1234"],
    ])
    assert [(j.title, j.headcount) for j in jobs] == [("高中语文教师", 2), ("高中英语教师", 1), ("高中数学教师", 3)]


def test_static_annex_and_merged_serial_numbers(public_site, session, settings):
    pages, requests = public_site
    key = "huairou_soe_2027"
    home = prepare(session, key)
    pages[home] = (
        f'<meta name="ArticleTitle" content="{FEEDS[key].pattern}">'
        '<script>var annex = \'<a href="./P001.xlsx">管培生招聘岗位.xlsx</a>'
        '<a href="https://example.com/wrong.xlsx">岗位表</a>\';</script>'
        '<p>网上报名的方式，考生可于2026年12月1日上午9:00至2027年2月28日24:00</p>'
    )
    pages[urljoin(home, "P001.xlsx")] = workbook(岗位需求=[
        ["序号", "单位名称", "招聘职位", "招聘人数"], [1, "国企", "管培生", 2], [2], [3, None, "研究员", 1],
    ])
    assert asyncio.run(run_source(session, settings, key))["positions"] == 2
    first, second = session.scalars(select(Position)).all()
    assert first.batch.application_end_at == datetime(2027, 3, 1, tzinfo=BEIJING)
    assert first.employer_name == second.employer_name
    assert len(requests) == 3


def test_query_download_and_header_validation(public_site, session, settings):
    pages, requests = public_site
    key = "yancheng_soe_2026"
    home = prepare(session, key)
    file = "/module/download/downfile.jsp?classid=0&filename=" + "f"*32 + ".xlsx"
    notice = FEEDS[key].seed
    title = "江苏省盐城市2026年国有企业引进优秀青年人才公告"
    pages[home] = f'<a href="{notice}">{title}</a>'
    pages[notice] = (
        f'<meta name="ArticleTitle" content="{title}">'
        f'<a href="{file}">人才岗位表</a><a href="/other?name=bad.xlsx">岗位表</a>'
    )
    pages[urljoin(home, file)] = workbook(市属=[
        ["主管部门（企业）名称", "单位（岗位）名称", "单位（岗位）代码", "招聘人数"],
        ["甲", "审计", "01", 2], [None, "会计", "02", 1], ["合计", None, None, 3],
    ])
    assert asyncio.run(run_source(session, settings, key))["positions"] == 2
    assert requests == [urljoin(home, "/robots.txt"), home, notice, urljoin(home, file)]
    with pytest.raises(ValueError, match="表头|未识别"):
        parse(key, [["单位", "名称", "人数"], ["甲", "会计", 2]])


def test_cross_year_and_fullwidth_clock():
    start, end = _window("报名以及修改和补充信息时间：2026年12月18日9∶00－2027年1月6日16:00", None)
    assert start == datetime(2026, 12, 18, 9, tzinfo=BEIJING)
    assert end == datetime(2027, 1, 6, 16, tzinfo=BEIJING)
    start, end = _window("报名时间为2026年9月28日上午9:00至10月16日下午5:00", None)
    assert (start.hour, end.hour) == (9, 17)


def test_fujian_department_table():
    from app.crawlers.notice_tables import parse_notice_tables

    html = (
        "<table><tr><td>单位</td><td>招聘人数</td><td>需求专业</td><td>政治面貌</td></tr>"
        "<tr><td>理学院</td><td>3</td><td>数学</td><td>不限</td></tr></table>"
    )
    job, = parse_notice_tables([html], "2026年甲大学公开招聘高层次人才方案")
    assert job.employer_name == "甲大学" and job.title == "理学院（高层次人才）"
    assert job.headcount == 3 and job.majors_raw == "数学"


def test_html_recruitment_and_merged_requirements(public_site, session, settings):
    key = "fujian_talent"
    pages, requests = public_site
    home = prepare(session, key)
    title = "2026年福建医科大学附属第一医院公开招聘高层次人才方案"
    notice = FEEDS[key].seed
    pages[home] = f'<a href="{notice}">{title}</a><a href="update">{title}更正公告</a>'
    pages[notice] = (
        f'<meta name="ArticleTitle" content="{title}">'
        '<meta name="PubDate" content="2026-03-09 16:00">'
        f'<p>报名时间：方案发布之日起至{datetime.now(BEIJING).year + 1}年12月31日，招满即止。</p>'
        '<table><tr><th>序号</th><th>岗位</th><th>人数</th><th>专业要求</th><th>学历学位要求</th></tr>'
        '<tr><td>1</td><td>内科</td><td> 2 </td><td rowspan="2">临床医学</td><td>博士</td></tr>'
        '<tr><td>2</td><td>外科</td><td>1</td><td>硕士</td></tr>'
        '<tr><td colspan="2">合计</td><td>3</td><td></td><td></td></tr></table>'
        '<table><tr><td>其他说明</td></tr><tr><td>不计入招聘人数</td></tr></table>'
    )
    assert asyncio.run(run_source(session, settings, key))["positions"] == 2
    assert requests.count(notice) == 1
    jobs = session.scalars(select(Position)).all()
    assert all(job.majors_raw == "临床医学" and "招满" in job.other_requirements for job in jobs)
    assert jobs[0].employer_name == "福建医科大学附属第一医院"
    batch = jobs[0].batch
    assert batch.application_start_at == datetime(2026, 3, 9, 16, tzinfo=BEIJING)
    assert batch.application_end_at.astimezone(BEIJING).day == 31


def test_health_totals_and_invalid_counts():
    rows = [
        ["序号", "单位名称", "岗位名称", "人数"],
        [1, "甲医院", "检验师", 3], [None, "合计", None, 3],
    ]
    job, = parse("sheyang_health_2027", rows)
    assert job.headcount == 3
    rows[1][-1] = -1
    with pytest.raises(ValueError, match="有效人数"):
        parse("sheyang_health_2027", rows)
