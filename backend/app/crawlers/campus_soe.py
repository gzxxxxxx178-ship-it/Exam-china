"""Public employer postings on university career services. No student login or application."""
import json
import re
from collections import Counter
from datetime import UTC, datetime, time
from urllib.parse import urljoin

import httpx

from app.crawlers.base import DiscoveredItem, ParsedLocation, ParsedPosition, ParsedRecruitment, RawPayload
from app.crawlers.official_jobs import BEIJING, Feed, OfficialJobs, _rolling_window
from app.domain.enums import LocationPrecision, RecruitmentStatus, RecruitmentType
from app.domain.status import effective_status


CAMPUS = {
    "zju_soe": Feed(
        "https://www.career.zju.edu.cn/jyxt/sczp/zpztgl/cxZpztList.zf", "",
        "浙江大学就业服务平台", RecruitmentType.SOE_DIRECTORY,
    ),
    "ysu_soe": Feed(
        "https://job.ysu.edu.cn/jyxt/sczp/zpztgl/cxZpztList.zf", "",
        "燕山大学就业服务平台", RecruitmentType.SOE_DIRECTORY,
    ),
}

# The portals' 国有企业 filter includes both central and local employers.
# Missing 国资委央企 tags alone never establish local ownership.
LOCAL = frozenset("""
首钢集团有限公司 唐山市城市发展集团有限公司 天津城建集团有限公司 天津第四市政建筑工程有限公司
天津路桥建设工程有限公司 徐工集团工程机械股份有限公司 徐州徐工农业装备科技有限公司
浙江省建设投资集团股份有限公司 浙江省环境科技股份有限公司 巨化集团有限公司
浙江交工集团股份有限公司 浙江交工国际工程有限公司 浙江省国际贸易集团有限公司
浙江省创业投资集团有限公司 浙江交投科教集团有限公司 浙江省台州机场管理有限公司
浙江省嘉兴机场管理有限公司 浙江省空港融资租赁有限公司 浙江空港数字科技有限公司
物产中大期货有限公司 物产中大化工集团有限公司 物产中大欧泰有限公司
物产中大国际贸易集团有限公司 物产中大云商有限公司 浙江物产环保能源股份有限公司
济南二机床集团有限公司 山东新华医疗器械股份有限公司 山东鲁抗医药股份有限公司
云鼎科技股份有限公司 洛阳工业控股集团有限公司 衡阳华菱钢管有限公司
广东省建筑设计研究院有限公司 广州市建筑集团有限公司 广州市城市建设开发有限公司
广州开发区产业基金投资集团有限公司 广州越秀数智科技有限公司
上海电气集团交通自动化系统有限公司 上海公路桥梁（集团）有限公司 上海氯碱化工股份有限公司
四川省宜宾普什集团有限公司 江西省交通投资集团有限责任公司 湖北交通投资集团有限公司
安徽江淮汽车集团股份有限公司 无锡威孚高科技集团股份有限公司 杭州前进齿轮箱集团股份有限公司
四川长虹电器股份有限公司 长虹美菱股份有限公司 北京城建设计发展集团股份有限公司
人形机器人（上海）有限公司 天津华惠安信建设工程有限公司 浙江省环保集团有限公司
浙江富春紫光环保股份有限公司 湖南华菱湘潭钢铁有限公司 浙江英特集团股份有限公司
四川省建筑设计研究院有限公司 首钢京唐钢铁联合有限责任公司
""".split())
CENTRAL_GROUPS = (
    "中国电建集团", "中国能源建设集团", "中国铁建", "中国铁路", "中铁上海设计院",
    "中铁二十四局", "中铁十六局", "中车齐齐哈尔", "中国中车", "中国建筑第",
    "中建一局", "中建二局", "中建三局", "中建四局", "中建五局", "中建六局", "中建七局",
    "中建八局", "中建安装集团", "中电信人工智能", "中电科数字", "中国电信股份",
    "中国移动通信集团", "中国联合网络通信", "中国核工业", "中国航发", "中国航天科技集团",
    "中国石油天然气", "中国石化", "中国海洋石油", "中国华能集团", "中国大唐集团",
    "国家电网", "中国南方电网", "国家能源集团", "国家电投集团", "中国船舶集团",
    "中国中煤", "中煤科工集团", "中国五矿", "中冶赛迪", "中冶瑞木", "中国一拖集团",
    "一重集团", "哈电集团", "中国宝武", "中材科技", "中国汽车工业工程有限公司",
    "秦皇岛玻璃工业研究设计院有限公司", "上海电力建筑工程有限公司",
)
EDUCATION = {"00": "不限", "01": "本科", "02": "本科及以上", "03": "硕士", "04": "硕士及以上", "05": "博士"}
GENERIC = re.compile(
    r"招聘(?:会|公告|简章|启事|信息|计划|周)|云聘会|直播带岗|双选会|宣讲会|详见|见附件|见简章|"
    r"岗位总览|招聘(?:正式|全面)?启动|校园招聘\s+|(?:招聘|校招|秋招|春招)(?:岗位)?[！!。]?$"
)
JOB_ID = re.compile(r"[a-zA-Z0-9]{32}")


def _category(row, employer):
    if row.get("dwxzdm") != "31" or employer in {"东北特殊钢集团股份有限公司", "中国石油国家卓越工程师学院"}:
        return None
    if employer in LOCAL:
        return RecruitmentType.SOE_LOCAL
    if employer.startswith(CENTRAL_GROUPS) or "02" in (row.get("byzd4") or "").split(","):
        return RecruitmentType.SOE_CENTRAL
    return None


def _form(page):
    # Same read-only search as “按职位列显示 → 单位性质 → 国有企业”.
    return {
        "send_by_bootstrap_table": "true",
        "searchModel.inputType": '{"zpzt":[""],"zwmc":[""],"dwmc":[""]}',
        "searchModel.selectType": '{"dwxzdm":["31"]}',
        "searchModel.dateType": "{}", "searchModel.numberType": "{}", "searchModel.inputSqlType": "0",
        "queryModel.showCount": "50", "queryModel.currentPage": str(page),
    }


def _posting(row, now):
    employer = (row.get("dwmc") or "").strip()
    name = (row.get("zwmc") or "").strip()
    category = _category(row, employer)
    key = row.get("zpxxbh") or ""
    if not (category and employer and name and JOB_ID.fullmatch(key)) or GENERIC.search(name):
        return None
    notice = (row.get("zpzt") or "").strip()
    if re.search(r"取消招聘|暂停报名|停止招聘|已招满|已截止", notice):
        return None
    start = None
    try:
        published = datetime.fromisoformat(row["fbsj"]).replace(tzinfo=BEIJING)
        deadline = datetime.strptime(row["tdjzrq"], "%Y-%m-%d").date()
        end = datetime.combine(deadline, time.max, BEIJING)
        # An employer's own application window can be shorter than the campus listing.
        if re.search(r"报名|网申|投递时间", notice):
            window = re.sub(r"网申时间|投递时间", "报名时间", notice)
            start, cutoff = _rolling_window(window, published)
            if cutoff:
                end = min(cutoff, end)
            elif re.search(r"开始报名|开放报名|报名时间|网申时间|投递时间", notice):
                return None
    except (KeyError, TypeError, ValueError):
        return None
    if published > now or end < now or (start and start > end):
        return None
    # Only retain public job fields. Do not archive the portal's entire JSON response.
    return {
        "id": key, "employer": employer, "unit": row.get("dwxxid"), "title": name,
        "category": category.value, "notice": notice, "start": start.isoformat() if start else None,
        "education": EDUCATION.get(row.get("zpxldm")), "published": published.isoformat(),
        "end": end.isoformat(), "kind": {"1": "全职", "2": "实习"}.get(row.get("zpdxdm")),
    }


def _panel(page, jobs):
    for link in page.css(".zp-info-left h4 a[onclick]"):
        match = re.match(r"setLink\('[\w]+',\s*'([a-zA-Z0-9]{32})',", link.attributes["onclick"])
        if not match or match[1] not in jobs:
            continue
        job = jobs[match[1]]
        if link.text(strip=True) != job["title"]:
            continue
        cells = [s.text(strip=True) for s in link.parent.parent.css(".zp-info-left-detail span")]
        if len(cells) == 5:
            count = re.fullmatch(r"(\d+)人", cells[4])
            yield match[1], {"location": cells[1], "count": int(count[1]) if count else None}


class CampusJobs(OfficialJobs):
    parser_version = "campus-soe-v1"
    max_pages = 24
    panel_limit = 8

    def __init__(self, client, key):
        super().__init__(client, key, CAMPUS[key])
        self.jobs = {}
        self.state = {}
        self.known = set()
        self.existing_ids = set()
        self.should_stop = None

    async def discover(self, cursor=None):
        index = self.feed.index
        listing = await self._page(index)
        if not listing.css_first('[searchname="dwxzdm"][itemvalue="31"]') or "getZpztzwList.zf" not in listing.html:
            raise ValueError("就业平台职位列表或国有企业筛选规则已变化")
        url = urljoin(index, "getZpztzwList.zf")
        now = datetime.now(BEIJING)
        self.jobs = {}
        candidates = {}
        for number in range(1, self.max_pages + 1):
            if self.should_stop and self.should_stop():
                break
            data = json.loads(await self._read(url, self.page_limit, form=_form(number)))
            if not isinstance(data, dict) or not isinstance(data.get("items"), list) or int(data.get("currentPage", -1)) != number:
                raise ValueError("就业平台返回的职位列表或页码异常")
            for row in data["items"]:
                job = _posting(row, now)
                if not job:
                    continue
                signature = (job["employer"], job["title"], job["education"], job["end"][:10])
                if signature not in self.known:
                    # Tied publication dates can reorder the same vacancies between pages.
                    previous = candidates.get(signature)
                    if previous is None or self._priority(job) < self._priority(previous):
                        candidates[signature] = job
            if number >= int(data["totalPage"]):
                break
        self.jobs = {job["id"]: job for job in candidates.values()}
        await self._supplement()
        return [
            DiscoveredItem(source_item_id=key, url=urljoin(index, f"ckZpgwXq.zf?zpxxbh={key}"),
                           title_hint=job["title"])
            for key, job in self.jobs.items()
        ]

    def _priority(self, job):
        return job["id"] not in self.existing_ids, job["id"]

    async def _supplement(self):
        # Employer panels often cover multiple jobs. Rotate a bounded number per pass.
        units = Counter(j["unit"] for j in self.jobs.values() if re.fullmatch(r"[a-zA-Z0-9]{1,64}", j["unit"] or ""))
        cache = {k: v for k, v in self.state.get("details", {}).items() if k in self.jobs}
        queue = [u for u in self.state.get("queue", []) if u in units]
        queued = set(queue)
        queue.extend(u for u, _ in units.most_common() if u not in queued)
        for unit in queue[:self.panel_limit]:
            if self.should_stop and self.should_stop():
                break
            url = urljoin(self.feed.index, f"ckZpgwList.zf?dwxxid={unit}")
            try:
                cache.update(_panel(await self._page(url), self.jobs))
            except (httpx.TransportError, httpx.HTTPStatusError):
                # Auxiliary information only. Explicit blocks still propagate.
                continue
        self.state = {"queue": queue[self.panel_limit:] + queue[:self.panel_limit], "details": cache}
        for key, detail in cache.items():
            self.jobs[key].update(detail)

    async def fetch(self, item):
        return RawPayload(
            source_item_id=item.source_item_id, source_url=item.url, canonical_url=item.url,
            fetched_at=datetime.now(UTC), http_status=200, content_type="application/json",
            body=json.dumps(self.jobs[item.source_item_id], ensure_ascii=False, sort_keys=True).encode(),
        )

    async def parse(self, payload):
        job = json.loads(payload.body)
        published = datetime.fromisoformat(job["published"])
        start = datetime.fromisoformat(job["start"]) if job.get("start") else None
        end = datetime.fromisoformat(job["end"])
        category = RecruitmentType(job["category"])
        location = job.get("location")
        timing = "按公告报名时间判断状态" if start else "按平台投递截止日推定在招"
        position = ParsedPosition(
            source_position_id=job["id"], employer_name=job["employer"], title=job["title"],
            headcount=job.get("count"), education=job["education"], position_attribute=job["kind"],
            other_requirements=f"{self.feed.organization}公开岗位。{timing}，"
                               "网申时间、单位归属及应聘条件请核对用人单位公告。",
            work_locations=[ParsedLocation(raw_text=location, precision=LocationPrecision.UNKNOWN,
                                           confidence=0.9)] if location else [],
        )
        return ParsedRecruitment(
            source_item_id=job["id"], source_batch_id=job["id"], title=job["notice"] or job["title"],
            organization_name=job["employer"], organization_type=category.value, recruitment_type=category,
            source_url=payload.source_url, publish_at=published, year=published.year,
            application_start_at=start, application_end_at=end,
            status=effective_status(RecruitmentStatus.OPEN, start, end, datetime.now(UTC)),
            positions=[position],
        )
