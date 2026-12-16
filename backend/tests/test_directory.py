import asyncio
from datetime import datetime
from io import BytesIO

import httpx
import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from app.crawlers.base import SourceAccessBlockedError
from app.crawlers.directory import DIRECTORIES, SITE, DirectoryJobs
from app.crawlers.official_jobs import BEIJING
from app.db.models import CrawlRun, Position, SourceRegistry
from app.seeds import load_sources
from app.services.ingestion import run_source

YEAR = datetime.now(BEIJING).year


def anchor(path, label):
    return f'<a href="{path.replace("&", "&amp;")}">{label}</a>'


def table(number, address="安徽 合肥市", count="2"):
    detail = anchor(f"/page/position-detail/{number}", "详情")
    return (
        "<table><tr><th>部门名称</th><th>职位名称</th><th>招考人数</th>"
        "<th>工作地点</th><th>职位详情</th></tr>"
        f"<tr><td>甲单位&gt;技术部</td><td>技术岗</td><td>{count}</td>"
        f"<td>{address}</td><td>{detail}</td></tr></table>"
    )


def configure(session, key):
    source = session.scalar(select(SourceRegistry).filter_by(key=key))
    source.crawl_policy = {"min_interval_seconds": 0}
    session.commit()
    return source


def test_rotation_reseed_retries_same_page_and_preserves_favorite(public_site, session, settings, client):
    pages, requests = public_site
    key = "directory_exam"
    source = configure(session, key)
    home = DIRECTORIES[key].index
    pages[home] = (
        anchor("/page/positions-exams/1/100", f"{YEAR}年安徽省考")
        + anchor("https://example.org/page/positions-exams/1/2", f"{YEAR}年四川省考")
    )
    a = "/page/positions/1/100?region=1"
    b = "/page/positions/1/100?region=2"
    next_page = a + "&page=2"
    pages[home + "/100"] = anchor(a, "合肥") + anchor(b, "芜湖")
    pages[SITE + a] = table(10) * 2 + anchor(next_page, "2")
    pages[SITE + b] = table(20, "安徽 芜湖市")
    pages[SITE + next_page] = 503

    def run(**kwargs):
        return asyncio.run(run_source(session, settings, key, **kwargs))

    assert run(dry_run=True)["positions"] == 1
    assert source.crawl_state is None and session.scalar(select(Position)) is None
    assert run()["new"] == 1
    original = session.scalars(select(Position)).one()
    original.is_favorite = True
    load_sources(session, settings.source_config_path)
    configure(session, key)
    session.expire_all()
    assert run()["changed"] == 1 and requests[-1] == SITE + b
    with pytest.raises(ValueError, match="安徽"):
        run()
    assert requests[-1] == SITE + next_page
    pages[SITE + next_page] = table(30)
    assert run()["changed"] == 0 and requests[-1] == SITE + b
    assert run()["changed"] == 1 and requests[-1] == SITE + next_page
    run()
    pages[SITE + a] = table(10, count="3")
    assert run()["changed"] == 1
    assert original.is_favorite and original.headcount == 3
    assert original.department == "技术部"
    assert len(session.scalars(select(Position)).all()) == 3
    info = client.get(f"/api/positions/{original.id}").json()
    assert info["from_directory"] and info["status"] == "UNKNOWN"
    assert info["source_url"] == SITE + "/page/position-detail/10"
    assert info["locations"][0]["city_name"] == "合肥市"
    assert requests.count(home + "/100") == 2  # dry run + first persisted visit


@pytest.mark.parametrize("key,kind,group,label,title,category", [
    ("directory_institution", 4, 16, "事业单位", "某市事业单位公开招聘", "PUBLIC_INSTITUTION"),
    ("directory_soe", 9, 9, "国企", "省属国有企业招聘", "SOE_DIRECTORY"),
])
def test_actual_location_and_provenance(public_site, session, settings, client, key, kind, group,
                                        label, title, category):
    pages, _ = public_site
    configure(session, key)
    home = DIRECTORIES[key].index
    path = f"/page/positions-exams/{kind}"
    year = f"?region=10&year={YEAR}"
    pages[home] = anchor(path + year, f"{YEAR}天津{label}职位表")
    pages[home + year] = anchor(path + "/20", "某集团实习") + anchor(path + "/21", title)
    area = f"/page/positions/{group}/21?region=101"
    pages[home + "/21"] = anchor(area, "市区")
    pages[SITE + area] = table(41, "山东 济南市", "若干") + table(42, "全国")
    assert asyncio.run(run_source(session, settings, key))["positions"] == 2
    coverage = client.get("/api/sources/coverage").json()
    info = next(s for s in coverage if s["key"] == key)
    assert info["provinces"] == ["山东省"] and info["position_count"] == 2
    assert info["authority_level"] == "DIRECTORY" and info["interval_minutes"] == 180
    jobs = client.get("/api/positions", params={"categories": category}).json()
    assert jobs["total"] == 2
    job = session.scalar(select(Position).filter_by(source_position_id="fenbi-41"))
    assert job.headcount is None and job.batch.recruitment_type == category
    data = client.get("/api/positions/export", params={"categories": category}).content
    sheet = load_workbook(BytesIO(data), read_only=True).active
    assert job.listing_url in {row[-2] for row in sheet.values}


def test_interrupt_resumes_next_province(public_site, session, settings):
    pages, requests = public_site
    key = "directory_exam"
    source = configure(session, key)
    home = DIRECTORIES[key].index
    pages[home] = ""
    for n, province in enumerate(("安徽", "浙江"), 1):
        pages[home] += anchor(f"/page/positions-exams/1/{n}", f"{YEAR}年{province}省考")
        area = f"/page/positions/1/{n}?region={n}"
        pages[home + f"/{n}"] = anchor(area, province)
        pages[SITE + area] = table(n, province)
    stop = iter((False, True))
    result = asyncio.run(run_source(session, settings, key, should_stop=lambda: next(stop)))
    assert result["interrupted"] and source.crawl_state["last"] == "安徽"
    run = session.scalars(select(CrawlRun)).one()
    assert run.status == "SKIPPED" and run.new_count == run.parsed_count == 1
    asyncio.run(run_source(session, settings, key, max_items=1))
    assert requests[-1] == SITE + "/page/positions/1/2?region=2"
    assert source.crawl_state["last"] == "浙江"


def test_only_skip_covered_exams(public_site):
    pages, _ = public_site
    pages[DIRECTORIES["directory_exam"].index] = (
        anchor("/page/positions-exams/1/200", f"{YEAR}年北京市考")
        + anchor("/page/positions-exams/1/201", f"{YEAR-1}年北京市考")
        + anchor("/page/positions-exams/1/300", f"{YEAR}年河南省考")
        + anchor("/page/positions-exams/1/400", f"{YEAR}年湖南省考")
    )

    async def discover():
        async with httpx.AsyncClient() as client:
            adapter = DirectoryJobs(client, "directory_exam")
            adapter.interval = 0
            adapter.prefer_official([
                ("beijing_exam", YEAR, "北京市考录公告"),
                ("hunan_exam", YEAR - 1, "湖南省考录公告"),
            ])
            return [item.source_item_id for item in await adapter.discover()]

    assert asyncio.run(discover()) == ["河南", "湖南"]


def test_rotate_topics_after_excluding_official_notice(public_site):
    pages, requests = public_site
    home = DIRECTORIES["directory_soe"].index
    path = "/page/positions-exams/9"
    year = f"?region=10&year={YEAR}"
    future = f"?region=10&year={YEAR+1}"
    pages[home] = (anchor(path + future, f"{YEAR+1}河北国企职位表")
                   + anchor(path + year, f"{YEAR}河北国企职位表"))
    pages[home + future] = anchor(path + "/4", "河北甲集团校园招聘")
    pages[home + year] = anchor(path + "/1", "市属国有企业公开招聘的")
    for n in (2, 3, 4):
        if n < 4:
            pages[home + year] += anchor(f"{path}/{n}", f"河北甲集团第{n}批招聘")
        area = f"/page/positions/9/{n}?department=HR"
        pages[home + f"/{n}"] = anchor(area, "甲集团")
        pages[SITE + area] = table(n, "河北 保定市")

    async def collect():
        async with httpx.AsyncClient() as client:
            state = {}
            for n in (2, 3, 4, 2):
                adapter = DirectoryJobs(client, "directory_soe")
                adapter.interval = 0
                adapter.state = state
                adapter.prefer_official([("shijiazhuang_soe", YEAR, "市属国有企业公开招聘的公告")])
                item, = await adapter.discover()
                result = await adapter.parse(await adapter.fetch(item))
                assert result.source_batch_id == f"fenbi-9-{n}"
                assert result.year == (YEAR + 1 if n == 4 else YEAR)

    asyncio.run(collect())
    assert requests.count(home + year) == 1


def test_refusal_pauses_shared_host_only(public_site, session, settings):
    pages, requests = public_site
    key = "directory_soe"
    configure(session, key)
    pages[DIRECTORIES[key].index] = 429
    with pytest.raises(SourceAccessBlockedError):
        asyncio.run(run_source(session, settings, key))
    with pytest.raises(SourceAccessBlockedError):
        asyncio.run(run_source(session, settings, "directory_exam"))
    assert len(requests) == 2
    health = dict(session.execute(select(SourceRegistry.key, SourceRegistry.health_status)).all())
    assert all(health[k] == "PAUSED" for k in DIRECTORIES)
    assert health["hunan_exam"] != "PAUSED"
