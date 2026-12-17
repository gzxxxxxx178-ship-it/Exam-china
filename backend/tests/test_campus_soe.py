import asyncio
import json
from datetime import datetime, timedelta
from io import BytesIO
from urllib.parse import parse_qs, urljoin

import httpx
import pytest
from openpyxl import Workbook
from sqlalchemy import select

from app.crawlers.base import SourceAccessBlockedError
from app.crawlers.campus_soe import CAMPUS, CampusJobs, _cohort, _posting
from app.crawlers.official_jobs import BEIJING, FEEDS
from app.db.models import Position, SourceRegistry
from app.domain.enums import RecruitmentType
from app.services.ingestion import run_source


INDEX = '<a searchname="dwxzdm" itemvalue="31">国有企业</a><script>var url="getZpztzwList.zf"</script>'
NOW = datetime.now(BEIJING)


def card(i, **extra):
    return dict({
        "dwmc": "中车齐齐哈尔车辆有限公司", "zwmc": "工艺工程师", "zpxxbh": f"{i:032x}",
        "dwxxid": "JG123", "dwxzdm": "31", "fbsj": str(NOW.date()), "tdjzrq": str((NOW + timedelta(days=5)).date()),
        "zpzt": "校园招聘", "zpxldm": "03", "zpdxdm": "1",
    }, **extra)


def test_only_classifiable_active_soe_positions():
    assert _posting(card(1), NOW)["category"] == "SOE_CENTRAL"
    assert _posting(card(1, dwmc="首钢集团有限公司"), NOW)["category"] == "SOE_LOCAL"
    assert _posting(card(1, dwmc="甲公司", byzd4="01,02"), NOW)["category"] == "SOE_CENTRAL"
    for change in [
        {"dwxzdm": "32"}, {"dwmc": "甲公司"}, {"zwmc": "集团招聘简章"},
        {"tdjzrq": "2000-01-01"}, {"tdjzrq": None}, {"zpxxbh": "invalid/../../id"},
        {"fbsj": "2099-01-01"},
        {"zwmc": "第十二期云聘会"}, {"zwmc": "集团2027届校园招聘正式启动"},
        {"zpzt": "暂时停止招聘"}, {"zpzt": "报名时间：2001年10月1日至2001年10月8日"},
    ]:
        assert _posting(card(1, **change), NOW) is None


def test_paginated_search_and_panel_rotation(monkeypatch, session, settings, client):
    pages = [[card(1, userModel="not-public")], [card(1), card(2, dwmc="首钢集团有限公司", dwxxid="JG456")]]
    calls = []
    original = httpx.AsyncClient

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path.endswith("cxZpztList.zf"):
            return httpx.Response(200, text=INDEX)
        if request.url.path.endswith("getZpztzwList.zf"):
            assert request.method == "POST"
            fields = parse_qs(request.content.decode())
            assert json.loads(fields["searchModel.selectType"][0]) == {"dwxzdm": ["31"]}
            page = int(fields["queryModel.currentPage"][0])
            return httpx.Response(200, json={"items": pages[page-1], "totalPage": len(pages), "currentPage": page})
        if request.url.path.endswith("ckZpgwXq.zf"):
            return httpx.Response(200, text="""
                <h2>首钢集团有限公司</h2><h3>工艺工程师</h3>
                <div class="zpgwms"><p>专业要求:材料科学与工程</p></div>""")
        unit = request.url.params["dwxxid"]
        calls.append(unit)
        key = 1 if unit == "JG123" else 2
        return httpx.Response(200, text=f"""
            <div class="zp-info-left"><h4><a onclick="setLink('{unit}', '{key:032x}', '企业');">工艺工程师</a></h4>
            <p class="zp-info-left-detail"><span>面议</span><span>北京市</span><span></span>
            <span>硕士</span><span>3人</span></p></div>""")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(CampusJobs, "panel_limit", 1)

    def collect(key):
        session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds": 0}
        return asyncio.run(run_source(session, settings, key))

    assert collect("ysu_soe")["new"] == 2
    assert collect("ysu_soe")["new"] == 0
    assert calls == ["JG123", "JG456"]
    assert collect("zju_soe")["new"] == 0
    jobs = session.scalars(select(Position)).all()
    assert {j.batch.recruitment_type for j in jobs} == {RecruitmentType.SOE_CENTRAL, RecruitmentType.SOE_LOCAL}
    assert {j.employer_name: j.majors_raw for j in jobs} == {
        "首钢集团有限公司": "材料科学与工程", "中车齐齐哈尔车辆有限公司": None}
    assert all(j.headcount == 3 and j.education == "硕士" for j in jobs)
    assert all(j.batch.application_start_at is None for j in jobs)
    assert client.get("/api/positions?statuses=OPEN").json()["total"] == 2
    # A newly inserted duplicate with a smaller id must not displace an existing record.
    pages[0].insert(0, card(0))
    assert collect("ysu_soe")["new"] == 0
    start = (NOW + timedelta(days=2)).strftime("%Y年%m月%d日")
    end = (NOW + timedelta(days=4)).strftime("%Y年%m月%d日")
    pages[0].append(card(3, zwmc="研发工程师", zpzt=f"网申时间：{start}9:00至{end}17:00"))
    assert collect("zju_soe")["new"] == 1
    assert client.get("/api/positions?statuses=UPCOMING&categories=SOE_CENTRAL").json()["total"] == 1
    assert client.get("/api/positions?statuses=OPEN").json()["total"] == 2
    assert all(b"not-public" not in p.read_bytes() for p in settings.raw_data_path.rglob("*") if p.is_file())


def test_search_respects_access_block(public_site, session, settings):
    pages, _ = public_site
    key = "ysu_soe"
    index = CAMPUS[key].index
    pages[index] = INDEX
    pages[urljoin(index, "getZpztzwList.zf")] = 429
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds": 0}
    with pytest.raises(SourceAccessBlockedError):
        asyncio.run(run_source(session, settings, key))
    assert session.scalar(select(SourceRegistry).filter_by(key="ysu_institution")).health_status == "PAUSED"
    assert session.scalar(select(SourceRegistry).filter_by(key="zju_soe")).health_status != "PAUSED"


def test_huiyang_separates_inline_notices_and_skips_expired(public_site, session, settings, client):
    pages, requests = public_site
    key = "huiyang_urban"
    index = FEEDS[key].index
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds": 0}
    host = "https://" + FEEDS[key].attachment_host
    date = (NOW + timedelta(days=2)).strftime("%Y年%m月%d日")
    end = (NOW + timedelta(days=6)).strftime("%Y年%m月%d日")
    pages[index] = f"""<div class="position-list"><ul>
        <li class="item"><div class="title">招聘公告｜惠阳区城市建设投资集团新批次招聘公告</div>
        报名时间：{date}9:00至{end}17:00<a href="{host}/new.xlsx">岗位信息汇总表</a></li>
        <li class="item"><div class="title">招聘公告|惠阳区城市建设投资集团上批次招聘公告</div>
        报名时间：2000年5月1日至2000年5月7日<a href="{host}/old.xlsx">岗位表</a></li>
        </ul></div>"""
    book = Workbook()
    book.active.append(["单位", "岗位名称", "招聘人数", "年龄要求", "学历要求（职称/证书）", "专业要求"])
    book.active.append(["甲公司", "技术专员", 1, "35岁", "本科", "机械"])
    book.active.append([None, None, 2, "40岁", "硕士", "机械"])
    book.active.append(["合计", "", 3])
    stream = BytesIO()
    book.save(stream)
    pages[host+"/new.xlsx"] = stream.getvalue()
    assert asyncio.run(run_source(session, settings, key))["positions"] == 2
    assert requests.count(index) == 1 and host+"/old.xlsx" not in requests
    assert client.get("/api/positions?statuses=UPCOMING&categories=SOE_LOCAL").json()["total"] == 2
    jobs = session.scalars(select(Position)).all()
    assert sum(j.headcount for j in jobs) == 3
    assert all(j.employer_name == "甲公司" for j in jobs)


def test_enterprise_notices_and_internal_exclusion(public_site, session, settings):
    pages, _ = public_site
    key = "cscec_second"
    index = FEEDS[key].index
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds": 0}
    pages[index] = '<a href="1.html">中建二局招聘启事</a><a href="2.html">研究院招聘启事</a>'
    end = (NOW + timedelta(days=7)).strftime("%Y年%m月%d日")
    text = (f"发布日期：{NOW:%Y-%m-%d}一、招聘岗位财务岗（2人）二、岗位职责负责核算。"
            f"请应聘人员于{end}前投递简历。工作地点：北京。")
    pages[index+"1.html"] = "面向全局公开招聘" + text
    pages[index+"2.html"] = text
    assert asyncio.run(run_source(session, settings, key))["positions"] == 1
    job = session.scalars(select(Position)).one()
    assert job.title == "财务岗" and job.headcount == 2
    assert job.batch.recruitment_type == RecruitmentType.SOE_CENTRAL

    key = "sichuan_soe"
    index = FEEDS[key].index
    session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds": 0}
    pages[index] = '<a href="1.shtml">四川港投研究有限公司校园招聘公告[12-16]</a>'
    pages[urljoin(index, "1.shtml")] = (
        "岗位名称：港航技术岗、船舶技术岗。（二）招聘人数：每个岗位1人，合计2人。"
        f"（三）工作地点：成都市。报名时间：{NOW:%Y年%m月%d日}至{end}。"
    )
    assert asyncio.run(run_source(session, settings, key))["positions"] == 2


def test_public_campus_employer_and_sector_must_agree():
    hospital = card(1, dwmc="嘉兴市第二医院", dwxzdm="23", zwmc="临床医师")
    assert _posting(hospital, NOW, public=True)["category"] == "PUBLIC_INSTITUTION"
    for changes in [{"dwxzdm":"21"}, {"dwmc":"某民营医院"}, {"zwmc":"校园招聘公告"}, {"dwxzdm":"31"}]:
        assert _posting(hospital | changes, NOW, public=True) is None
    assert _posting(hospital, NOW) is None
    assert _posting(card(2, dwmc="北京北方华创微电子装备有限公司"), NOW)["category"] == "SOE_LOCAL"
    assert _posting(card(3, dwmc="上海宝信软件股份有限公司"), NOW)["category"] == "SOE_CENTRAL"


def test_institution_list_and_cross_school_dedup(session, settings, monkeypatch):
    original = httpx.AsyncClient
    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path.endswith("cxZpztList.zf"):
            return httpx.Response(200, text=INDEX + "".join(
                f'<a searchname="dwxzdm" itemvalue="{n}"></a>' for n in (21, 22, 23, 29)))
        fields = parse_qs(request.content.decode())
        assert json.loads(fields["searchModel.selectType"][0]) == {"dwxzdm": ["21", "22", "23", "29"]}
        items = [card(1, dwmc="辽宁工业大学", dwxzdm="21", dwxxid="", zpzt="2027届校园招聘"), card(2)]
        return httpx.Response(200, json={"items":items, "currentPage":1, "totalPage":1})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(CampusJobs, "detail_limit", 0)
    for key, expected in [("ysu_institution", 1), ("zju_institution", 0)]:
        session.scalar(select(SourceRegistry).filter_by(key=key)).crawl_policy = {"min_interval_seconds": 0}
        assert asyncio.run(run_source(session, settings, key))["new"] == expected
    pos = session.scalars(select(Position)).one()
    assert pos.batch.recruitment_type == RecruitmentType.PUBLIC_INSTITUTION
    assert "合同制" in pos.other_requirements
    assert pos.graduate_year == "2027" and pos.batch.audience_type == "FRESH_GRADUATE"


def test_graduation_cohort_is_distinct_from_recruitment_year():
    assert _cohort("某集团2027届校园招聘") == "2027"
    assert _cohort("2027年应届高校毕业生校园招募公告") == "2027"
    for title in ("2027年招聘", "2026届及2027届招聘", "2026、27届毕业生", "2027届及往届", "2027届实习生"):
        assert _cohort(title) is None
