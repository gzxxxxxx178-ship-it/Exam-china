"""Public employer postings on university career services. No student login or application."""
import json
import re
from collections import Counter
from dataclasses import replace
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

CAMPUS.update({
    key.replace("_soe", "_institution"): replace(feed, category=RecruitmentType.PUBLIC_INSTITUTION)
    for key, feed in CAMPUS.items()
})

# Education and healthcare codes also include private employers. Require both the
# expected sector and an identified public institution, never infer staffing type.
PUBLIC_UNITS = {
    "21": frozenset("""
武汉大学 辽宁工业大学 宁波幼儿师范高等专科学校（宁波教育学院） 浙江农业商贸职业学院
云南机电职业技术学院 运城学院 四川交通职业技术学院 浙江理工大学 山西电子科技学院
海南医科大学（海南省医学科学院） 锦州医科大学 华中农业大学 中国科学技术大学
浙江安防职业技术学院 星海音乐学院 湖北职业技术学院 电子科技大学 上海大学 徐州医科大学
萍乡学院 南昌医学院 长安大学
""".split()),
    "22": frozenset("""
北京亦庄实验中学 佛山市顺德区第一中学 东莞外国语学校 北京学校 北京大学附属中学
北京市第四中学 北京市大峪中学 重庆市南开中学校
""".split()),
    "23": frozenset("""
嘉兴市第二医院 杭州市第七人民医院（杭州市心理危机研究与干预中心） 泰州市第二人民医院
中山大学中山眼科中心 上海市皮肤病医院 苏州市中医医院 昆明市延安医院（昆明市干部疗养院）
普洱市人民医院 汕头大学医学院口腔医院 南昌大学附属眼科医院 苏州大学附属第一医院
浙江省立同德医院（浙江省精神卫生研究院） 浙江大学医学院附属第四医院
浙江大学医学院附属口腔医院（浙江省口腔医院） 台州市立医院 广西医科大学第一附属医院
上海交通大学医学院附属瑞金医院卢湾分院 苏州市广济医院（苏州市精神卫生中心、苏州市心理卫生中心）
徐州市口腔医院 云南大学附属医院（云南省第二人民医院、云南省眼科医院）
厦门大学附属第一医院 无锡市锡山人民医院 山西省人民医院 嘉兴市第一医院 广州市妇女儿童医疗中心
中南大学湘雅三医院 广东省人民医院 复旦大学附属妇产科医院
温州医科大学附属第二医院（温州医科大学附属育英儿童医院） 南华大学附属南华医院
南华大学附属第一医院 莆田学院附属医院 浙江大学医学院附属妇产科医院（浙江省妇女医院、浙江省妇女保健院）
厦门市妇幼保健院 昆明市儿童医院 上海市黄浦区精神卫生中心 昆明医科大学第一附属医院（云南省皮肤病医院）
云南省肿瘤医院 云南省阜外心血管病医院 苏州市立医院 宁波大学附属第一医院 西南医科大学附属医院
仙居县人民医院 新疆生产建设兵团医院
""".split()),
    "29": frozenset("""
国家知识产权局专利局 国家知识产权局专利局专利审查协作北京中心 国家知识产权局专利局专利审查协作河南中心
福建省特种设备检验研究院 中国人民银行清算总中心 绍兴市新闻传媒中心
中国科学院工业人工智能研究所 北京市公共人力资源服务中心 中国原子能科学研究院
唐山市环境规划科学研究院（唐山市生态环境宣传教育中心） 深圳市规划和自然资源调查测绘中心
""".split()),
}

BOARDS = {
    "zjgsu_soe": Feed("https://jyw.zjgsu.edu.cn/career/zpxx/zpxx", "",
                      "浙江工商大学智慧就业服务平台", RecruitmentType.SOE_DIRECTORY),
    "cuhk_soe": Feed("https://career.cuhk.edu.cn/job/search", "",
                     "香港中文大学（深圳）职业规划与发展处", RecruitmentType.SOE_DIRECTORY),
}
CAMPUS.update(BOARDS)

# The portals' 国有企业 filter includes both central and local employers.
# Missing 国资委央企 tags alone never establish local ownership.
LOCAL = frozenset("""
北京北方华创微电子装备有限公司 北方华创真空技术有限公司 加西贝拉压缩机有限公司
中国北方稀土（集团）高科技股份有限公司 北京亦庄投资控股有限公司 河北港口集团有限公司
天津银行股份有限公司 湖北省招标股份有限公司 国泰君安期货有限公司
杭州地铁运营有限公司 杭州地铁科技有限公司 杭州杭钢对外经济贸易有限公司
国泰海通证券股份有限公司临海巾山中路证券营业部 国泰海通证券股份有限公司杭州学院路证券营业部
河北冀中云智科技有限公司 冀中能源股份有限公司 陕西交通控股集团有限公司
广州医药集团有限公司 广州开发区投资集团有限公司 广州市市政工程试验检测有限公司
浙江省创新投资集团有限公司 浙江英特药业有限责任公司 杭州市实业投资集团有限公司
厦门金圆投资集团有限公司 厦门翔业集团有限公司 厦门钨业股份有限公司
江西国泰集团股份有限公司 北京国际工程咨询有限公司 深圳市特发集团有限公司
江苏凤凰出版传媒集团有限公司 申能股份有限公司 四川九洲投资控股集团有限公司
上海汇众汽车制造有限公司 百联集团有限公司 广西柳工机械股份有限公司
潍柴雷沃智慧农业科技股份有限公司 陕西法士特汽车传动集团有限责任公司
物产中大集团股份有限公司 浙江省土产畜产进出口集团有限公司 浙商中拓集团股份有限公司
广东粤海水务股份有限公司 太重集团（上海）装备技术有限公司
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
    "中信证券股份有限公司", "中信期货有限公司", "招商证券股份有限公司", "中国邮政储蓄银行股份有限公司",
    "中国信达资产管理股份有限公司", "中国长城资产管理股份有限公司", "中国建银投资有限责任公司",
    "华润金控投资有限公司", "中化能源科技有限公司", "中国电信集团有限公司", "中移动信息技术有限公司",
    "中航工业南京伺服控制系统有限公司", "中冶京诚工程技术有限公司", "中国二十冶集团有限公司",
    "中材建设有限公司", "许继集团有限公司", "东风汽车集团有限公司", "中铁建南沙投资发展有限公司",
    "哈尔滨电机厂（镇江）有限责任公司", "中建铁路投资建设集团", "中国建筑股份有限公司",
    "上海航天设备制造总厂有限公司", "上海电力设计院有限公司", "鞍钢集团工程技术有限公司",
    "有研纳微新材料（北京）有限公司", "有研金属复合材料（廊坊）有限公司", "乐凯光电材料有限公司",
    "河北圣雪大成唐山制药有限责任公司", "惠阳航空螺旋桨有限责任公司", "哈尔滨东安汽车动力股份有限公司",
    "中国机械科学研究总院集团有限公司", "贵州航天林泉电机有限公司", "贵州航天凯山石油仪器有限公司",
    "航天科工惯性技术有限公司", "西南通信研究所（中国电子科技集团公司第三十研究所）",
    "上海宝信软件股份有限公司", "中车青岛四方机车车辆股份有限公司", "中国人民保险集团股份有限公司",
    "中国人民财产保险股份有限公司", "中核苏阀科技实业股份有限公司", "中南钻石有限公司",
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


def _form(page, codes=("31",)):
    # Same read-only search as “按职位列显示 → 单位性质 → 国有企业”.
    return {
        "send_by_bootstrap_table": "true",
        "searchModel.inputType": '{"zpzt":[""],"zwmc":[""],"dwmc":[""]}',
        "searchModel.selectType": json.dumps({"dwxzdm": codes}, separators=(",", ":")),
        "searchModel.dateType": "{}", "searchModel.numberType": "{}", "searchModel.inputSqlType": "0",
        "queryModel.showCount": "50", "queryModel.currentPage": str(page),
    }


def _cohort(notice):
    """Only take an explicit, unambiguous graduating class, never a recruitment year."""
    text = re.sub(r"\s+", "", notice)
    if len(set(re.findall(r"20\d{2}", text))) != 1 or re.search(
        r"不限|往届|社招|社会招聘|实习|[、/至及和~—-]\d{2}届", text
    ):
        return None
    match = re.search(r"(20\d{2})(?:届|年?应届(?:高校)?毕业生)", text)
    return match[1] if match else None


def _posting(row, now, *, public=False, category=None):
    employer = (row.get("dwmc") or "").strip()
    name = (row.get("zwmc") or "").strip()
    if public:
        if employer not in PUBLIC_UNITS.get(row.get("dwxzdm"), ()):
            return None
        category = RecruitmentType.PUBLIC_INSTITUTION
    elif category is None:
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
        "category": category.value, "notice": notice, "cohort": _cohort(notice), "start": start.isoformat() if start else None,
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


def _major_requirement(page, job):
    headings = {h.text(strip=True) for h in page.css("h2,h3,h4")}
    if not {job["title"], job["employer"]} <= headings:
        return None
    for node in page.css(".zpgwms > p"):
        match = re.fullmatch(r"专业要求\s*[:：]\s*(.{1,500})", node.text(strip=True))
        if match:
            value = match[1].strip()
            # A default 不限 can coexist with detailed restrictions in an attachment.
            if value not in {"不限", "无", "无要求", "专业不限", "未填写", "暂无"}:
                return value
    return None


class CampusJobs(OfficialJobs):
    parser_version = "campus-v2"
    max_pages = 24
    panel_limit = 8
    detail_limit = 3
    shared_posting_url = False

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
        public = self.feed.category == RecruitmentType.PUBLIC_INSTITUTION
        codes = tuple(PUBLIC_UNITS) if public else ("31",)
        if "getZpztzwList.zf" not in listing.html or any(
            not listing.css_first(f'[searchname="dwxzdm"][itemvalue="{code}"]') for code in codes
        ):
            raise ValueError("就业平台职位列表或单位性质筛选规则已变化")
        url = urljoin(index, "getZpztzwList.zf")
        now = datetime.now(BEIJING)
        self.jobs = {}
        candidates = {}
        for number in range(1, self.max_pages + 1):
            if self.should_stop and self.should_stop():
                break
            data = json.loads(await self._read(url, self.page_limit, form=_form(number, codes)))
            if not isinstance(data, dict) or not isinstance(data.get("items"), list) or int(data.get("currentPage", -1)) != number:
                raise ValueError("就业平台返回的职位列表或页码异常")
            for row in data["items"]:
                job = _posting(row, now, public=public)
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
        previous_majors = self.state.get("majors", {})
        self.state = {"queue": queue[self.panel_limit:] + queue[:self.panel_limit], "details": cache}
        for key, detail in cache.items():
            self.jobs[key].update(detail)

        # Read only the structured requirement for this vacancy, never copy the
        # general announcement, contact panel or a sibling vacancy's requirements.
        majors = {k: v for k, v in previous_majors.items() if k in self.jobs}
        # ZJU limits detail traffic. Keep both of its feeds on list and employer pages.
        if self.key not in {"ysu_soe", "ysu_institution"}:
            return
        pending = [k for k in self.jobs if k not in majors]
        for key in pending[:self.detail_limit]:
            if self.should_stop and self.should_stop():
                break
            try:
                detail = await self._page(urljoin(self.feed.index, f"ckZpgwXq.zf?zpxxbh={key}"))
            except (httpx.TransportError, httpx.HTTPStatusError):
                continue
            majors[key] = _major_requirement(detail, self.jobs[key])
        self.state["majors"] = majors
        for key, value in majors.items():
            if value:
                self.jobs[key]["major"] = value

    async def fetch(self, item):
        return RawPayload(
            source_item_id=item.source_item_id, source_url=item.url,
            # Keep the public link intact while tracking each position's revisions separately.
            canonical_url=f"{item.url}#position-{item.source_item_id}" if self.shared_posting_url else item.url,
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
        warning = "事业单位发布的岗位可能为合同制，编制情况请查原文。" if category == RecruitmentType.PUBLIC_INSTITUTION else ""
        if job.get("cohort"):
            warning += "毕业届别来自招聘主题，具体毕业时间范围请查原文。"
        position = ParsedPosition(
            source_position_id=job["id"], employer_name=job["employer"], title=job["title"],
            headcount=job.get("count"), education=job["education"], position_attribute=job["kind"],
            majors_raw=job.get("major"), graduate_year=job.get("cohort"),
            other_requirements=f"{self.feed.organization}公开岗位。{timing}，"
                               f"网申时间、单位归属及应聘条件请核对用人单位公告。{warning}",
            work_locations=[ParsedLocation(raw_text=location, precision=LocationPrecision.UNKNOWN,
                                           confidence=0.9)] if location else [],
        )
        return ParsedRecruitment(
            audience_type="FRESH_GRADUATE" if job.get("cohort") else None,
            source_item_id=job["id"], source_batch_id=job["id"], title=job["notice"] or job["title"],
            organization_name=job["employer"], organization_type=category.value, recruitment_type=category,
            source_url=payload.source_url, publish_at=published, year=published.year,
            application_start_at=start, application_end_at=end,
            status=effective_status(RecruitmentStatus.OPEN, start, end, datetime.now(UTC)),
            positions=[position],
        )
