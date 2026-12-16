"""Low-frequency discovery of public recruitment notices and their job lists."""
import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, time as day_time
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from zipfile import BadZipFile
from zoneinfo import ZoneInfo

import httpx
from openpyxl.utils.exceptions import InvalidFileException
from selectolax.parser import HTMLParser
from xlrd.biffh import XLRDError

from app.crawlers.base import DiscoveredItem, ParsedRecruitment, RawPayload, SourceAccessBlockedError
from app.crawlers.job_tables import identity, parse_book, parse_chengtong
from app.domain.enums import RecruitmentStatus, RecruitmentType
from app.domain.status import effective_status


@dataclass(frozen=True)
class Feed:
    index: str
    pattern: str
    organization: str
    category: RecruitmentType
    region: str = ""
    attachment_host: str | None = None
    single_notice: bool = False


FEEDS = {
    "beijing_exam": Feed(
        "https://www.beijing.gov.cn/gongkai/rsxx/gwyzk/index.html",
        r"北京市各级机关20\d{2}年度考试录用公务员公告", "北京市公务员局",
        RecruitmentType.CIVIL_SERVICE_PROVINCE, "北京市",
    ),
    "hunan_exam": Feed(
        "https://www.hxw.gov.cn/", r"湖南省20\d{2}年考试录用公务员(?:专题)?",
        "湖南省公务员局", RecruitmentType.CIVIL_SERVICE_PROVINCE, "湖南省", "img.hxw.gov.cn",
    ),
    "henan_exam_2026": Feed(
        "https://www.nanyang.gov.cn/2026/01-06/1369249.html",
        r"河南省2026年度统一考试录用公务员公告", "河南省公务员局",
        RecruitmentType.CIVIL_SERVICE_PROVINCE, "河南省", "oss.nanyang.gov.cn", True,
    ),
    "hubei_exam_2026": Feed(
        "https://www.hbhr.gov.cn/hrqxxgk/xxgkml/gwyzk/202601/t20260113_745973.html",
        r"湖北省2026年度省市县乡考试录用公务员招考职位表", "湖北省人事考试网",
        RecruitmentType.CIVIL_SERVICE_PROVINCE, "湖北省", single_notice=True,
    ),
    "beijing_institution": Feed(
        "https://rsj.beijing.gov.cn/xxgk/gkzp/",
        r"(?!.*(?:拟聘|更正|补充公告|面试公告|成绩|延期|取消)).+公开招聘.*公告.*",
        "北京市人力资源和社会保障局", RecruitmentType.PUBLIC_INSTITUTION, "北京市",
    ),
    "shijiazhuang_soe": Feed(
        "https://gzw.sjz.gov.cn/", r"石家庄市市属国有企业.*公开招聘.*公告",
        "石家庄市国资委", RecruitmentType.SOE_LOCAL, "河北省石家庄市",
    ),
    "chengtong_hq": Feed(
        "https://www.cctgroup.com.cn/cctgroup/rlzy/rczp/index.html",
        r"中国诚通控股集团有限公司总部.*公开招聘公告", "中国诚通控股集团有限公司",
        RecruitmentType.SOE_CENTRAL,
    ),
}
BEIJING = ZoneInfo("Asia/Shanghai")
DATE = r"(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日(?:(\d{1,2})[:：](\d{2}))?"


class UnsupportedNotice(ValueError):
    """An individual notice has no supported table. Continue to the next notice."""


def _window(text: str, published: datetime | None):
    text = re.sub(r"\s+", "", text)
    match = re.search(
        r"(?:提交报考申请。报考者可于|资格初审报考者可于|(?:网上)?报名(?:截止)?时间[:：]?)"
        r"(即日起至)?" + DATE + r"(?:(?:至|—|-|到)+" + DATE + r")?", text
    )
    if not match or not match[2]:
        return None, None
    year = int(match[2])

    def point(index, end=False):
        _, month, day, hour, minute = match.groups()[index:index+5]
        y = int(match.groups()[index] or year)
        clock = day_time(int(hour), int(minute)) if hour else (day_time.max if end else day_time.min)
        return datetime.combine(datetime(y, int(month), int(day)), clock, BEIJING)

    if match[8]:
        start, end = point(1), point(6, True)
        office = re.match(
            r"[，,](?:工作日)?上午(\d{1,2})[:：](\d{2})[-至]\d{1,2}[:：]\d{2}"
            r"[，,]下午\d{1,2}[:：]\d{2}[-至](\d{1,2})[:：](\d{2})", text[match.end():]
        )
        if office and not match[5] and not match[10]:
            start = start.replace(hour=int(office[1]), minute=int(office[2]))
            end = end.replace(hour=int(office[3]), minute=int(office[4]), second=0, microsecond=0)
        if end < start:
            raise ValueError("公告报名起止时间顺序异常")
        return start, end
    if match[1] or "截止" in match[0]:
        return published if match[1] else None, point(1, True)
    return None, None


def _meta(page, name):
    node = page.css_first(f'meta[name="{name}"]')
    return node.attributes.get("content") if node else None


def _links(page, base):
    for link in page.css("a[href]"):
        href = link.attributes.get("href")
        if href:
            label = link.attributes.get("title") or link.text(strip=True)
            yield link, re.sub(r"\s+", "", label), urljoin(base, href)


class OfficialJobs:
    parser_version = "official-jobs-v1"
    page_limit = 3 * 1024**2

    def __init__(self, client: httpx.AsyncClient, key: str, feed: Feed | None = None):
        self.client = client
        self.key = key
        self.feed = feed or FEEDS[key]
        self.limit = 10 * 1024**2
        self.interval = 2.0
        self._last_request = 0.0
        self._robots = {}

    def _allowed(self, url: str):
        target = urlsplit(url)
        return (target.scheme == "https" and target.netloc in
                {urlsplit(self.feed.index).netloc, self.feed.attachment_host})

    async def _request(self, url: str, limit: int, robots=False):
        wait = self._last_request + self.interval - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request = time.monotonic()
        async with self.client.stream("GET", url, follow_redirects=False) as response:
            if robots and response.status_code in (404, 410):
                return b""
            if response.status_code in (401, 403, 412, 429) or response.is_redirect:
                raise SourceAccessBlockedError(f"来源返回 {response.status_code}，已暂停，请检查公开入口")
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > limit:
                    raise ValueError("公告或附件超过大小限制")
                data.extend(chunk)
            return bytes(data)

    async def _read(self, url: str, limit: int):
        if not self._allowed(url):
            raise ValueError("非指定官网的链接，已停止下载")
        host = urlsplit(url).netloc
        if host not in self._robots:
            rules = RobotFileParser()
            body = await self._request(urljoin(url, "/robots.txt"), 512 * 1024, robots=True)
            rules.parse(body.decode("utf-8", "replace").splitlines())
            self._robots[host] = rules
        rules = self._robots[host]
        agent = self.client.headers["user-agent"]
        if not rules.can_fetch(agent, url):
            raise SourceAccessBlockedError("robots.txt 禁止访问该路径")
        self.interval = max(self.interval, rules.crawl_delay(agent) or 0)
        return await self._request(url, limit)

    async def _page(self, url):
        page = HTMLParser(await self._read(url, min(self.limit, self.page_limit)))
        if page.css_first('input[type="password"], iframe[src*="captcha"]') or re.search(
            r"访问验证|请完成安全验证|访问过于频繁|请输入验证码", page.text(strip=True)[:300]
        ):
            raise SourceAccessBlockedError("官网要求访问验证，已暂停")
        return page

    async def discover(self, cursor=None):
        if self.feed.single_notice:
            return [DiscoveredItem(source_item_id=identity(self.feed.index), url=self.feed.index)]
        page = await self._page(self.feed.index)
        items = {}
        for _, title, url in _links(page, self.feed.index):
            if self._allowed(url) and re.fullmatch(self.feed.pattern, title):
                key = identity(url)
                items[key] = DiscoveredItem(source_item_id=key, url=url, title_hint=title)
        return list(items.values())

    async def fetch(self, item: DiscoveredItem):
        url = str(item.url)
        page = await self._page(url)
        title = _meta(page, "ArticleTitle") or item.title_hint
        if not title or not re.fullmatch(self.feed.pattern, re.sub(r"\s+", "", title)):
            raise UnsupportedNotice("公告标题与栏目不匹配")
        for node in page.css("script, style"):
            node.decompose()
        if self.key == "chengtong_hq":
            text = "\n".join(p.text(strip=True) for p in page.css("p"))
        else:
            main = page.css_first(".TRS_UEDITOR, .time_ap") or page.root
            text = re.sub(r"\s+", " ", main.text(separator=" ", strip=True))
        files = {}
        if self.key != "chengtong_hq":
            remaining = self.limit
            for node, label, href in _links(page, url):
                if self.key == "hunan_exam":
                    label = node.parent.text(strip=True)
                if not urlsplit(href).path.lower().endswith((".xls", ".xlsx")) or href in files:
                    continue
                if not re.search(r"岗位(?:信息|需求|计划|表|及要求)|招聘计划表|招考简章|招录职位表|招聘职位表|公务员.*职位表", label):
                    continue
                if len(files) >= 6:
                    raise ValueError("公告中的职位表数量超过限制")
                data = await self._read(href, remaining)
                remaining -= len(data)
                files[href] = {"label": label, "data": base64.b64encode(data).decode("ascii")}
            if not files:
                raise UnsupportedNotice(f"未找到支持的 Excel 岗位表：{title}")
        snapshot = {"title": title, "published": _meta(page, "PubDate"), "text": text, "files": files}
        return RawPayload(
            source_item_id=item.source_item_id, source_url=item.url, canonical_url=item.url,
            fetched_at=datetime.now(UTC), http_status=200, content_type="application/json",
            body=json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode(),
        )

    async def parse(self, payload: RawPayload):
        doc = json.loads(payload.body)
        text, title = doc["text"], doc["title"]
        published = (datetime.fromisoformat(doc["published"]).replace(tzinfo=BEIJING)
                     if doc["published"] else None)
        year_match = re.search(r"(20\d{2})[年届]", title)
        year = int(year_match[1]) if year_match else published.year if published else None
        start, end = _window(text, published)
        positions = []
        if self.key == "chengtong_hq":
            positions = parse_chengtong(text, self.feed.organization)
        for file in doc["files"].values():
            try:
                positions.extend(parse_book(
                    self.key, base64.b64decode(file["data"]), self.feed.region, file["label"]
                ))
            except (BadZipFile, InvalidFileException, XLRDError, KeyError) as exc:
                raise ValueError(f"无法读取 Excel 附件：{file['label'][:100]}") from exc
        if not positions or len({p.source_position_id for p in positions}) != len(positions):
            raise ValueError("岗位为空或岗位标识重复，未写入该公告")
        batch = (f"{self.key}-{year}" if self.feed.category == RecruitmentType.CIVIL_SERVICE_PROVINCE
                 else f"{self.key}-{payload.source_item_id}")
        return ParsedRecruitment(
            source_item_id=payload.source_item_id, source_batch_id=batch, title=title,
            organization_name=self.feed.organization, organization_type=self.feed.category.value,
            recruitment_type=self.feed.category, source_url=payload.source_url,
            publish_at=published, year=year, application_start_at=start, application_end_at=end,
            status=effective_status(RecruitmentStatus.UNKNOWN, start, end, datetime.now(UTC)),
            positions=positions,
        )
