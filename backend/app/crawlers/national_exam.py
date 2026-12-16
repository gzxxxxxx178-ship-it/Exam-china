import asyncio
import html
import json
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
from selectolax.parser import HTMLParser

from app.crawlers.base import (
    DiscoveredItem,
    ParsedEvent,
    ParsedRecruitment,
    RawPayload,
)
from app.domain.enums import RecruitmentStatus, RecruitmentType
from app.domain.status import effective_status


CHINA_TZ = ZoneInfo("Asia/Shanghai")
CONSTANTS_URL = (
    "http://dl.scs.gov.cn/pp/gkweb/core/web/ui/js/core/core-constant.js"
)
HOME_API_TEMPLATE = "http://dl.scs.gov.cn/api/gkhome/article/{exam_id}"
ARTICLE_API_TEMPLATE = "http://dl.scs.gov.cn/api/article/{article_id}"
DETAIL_PAGE = (
    "http://bm.scs.gov.cn/pp/gkweb/core/web/ui/business/article/articledetail.html"
)
ALLOWED_GROUPS = {"招考公告", "公告公示"}


def _millis_to_datetime(value: int | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value / 1000, tz=UTC)


def _plain_text(content: str) -> str:
    tree = HTMLParser(html.unescape(content or ""))
    return re.sub(r"\s+", "", tree.text(separator=" ", strip=True))


def _event_type(title: str) -> str:
    rules = (
        ("拟录用", "PUBLIC_NOTICE"),
        ("公示", "PUBLIC_NOTICE"),
        ("补充录用", "SUPPLEMENT"),
        ("调剂", "ADJUSTMENT"),
        ("准考证", "ADMISSION_TICKET"),
        ("笔试成绩", "WRITTEN_RESULT"),
        ("笔试", "WRITTEN_EXAM"),
        ("面试", "INTERVIEW"),
        ("体检", "MEDICAL"),
        ("报名", "REGISTRATION"),
    )
    return next((value for keyword, value in rules if keyword in title), "ANNOUNCEMENT")


def _status_for_event(event_type: str) -> RecruitmentStatus:
    return {
        "PUBLIC_NOTICE": RecruitmentStatus.RESULT,
        "INTERVIEW": RecruitmentStatus.INTERVIEW,
        "WRITTEN_RESULT": RecruitmentStatus.EXAM,
        "WRITTEN_EXAM": RecruitmentStatus.EXAM,
        "ADMISSION_TICKET": RecruitmentStatus.EXAM,
        "MEDICAL": RecruitmentStatus.RESULT,
    }.get(event_type, RecruitmentStatus.UNKNOWN)


WINDOW = (
    r"(?P<year>\d{4})年(?P<sm>\d{1,2})月(?P<sd>\d{1,2})日"
    r"(?P<sh>\d{1,2}):(?P<smin>\d{2})至"
    r"(?:(?P<eyear>\d{4})年)?(?P<em>\d{1,2})月(?P<ed>\d{1,2})日"
    r"(?P<eh>\d{1,2}):(?P<emin>\d{2})"
)


def _application_window(text: str) -> tuple[datetime | None, datetime | None]:
    text = re.sub(r"\s+", "", text).replace("：", ":")
    # 2027 年的注册认证窗口比实际报名早一天，优先按正式报名标签提取。
    match = re.search(r"(?:报名和提交报考申请|提交报考申请|报名)的?时间为?:?" + WINDOW, text)
    if not match:
        match = re.search(
            r"报考者可于" + WINDOW + r"(?=$|[^。；]{0,80}(?:报名|提交报考申请))", text
        )
    if not match:
        return None, None
    return _window_dates(match)


def _window_dates(match: re.Match) -> tuple[datetime, datetime]:
    values = {key: int(value) if value else None for key, value in match.groupdict().items()}
    end_year = values["eyear"] or values["year"]
    start = datetime(
        values["year"], values["sm"], values["sd"], values["sh"], values["smin"], tzinfo=CHINA_TZ
    )
    midnight = values["eh"] == 24 and values["emin"] == 0
    end = datetime(
        end_year, values["em"], values["ed"], 0 if midnight else values["eh"],
        values["emin"], tzinfo=CHINA_TZ,
    ) + timedelta(days=int(midnight))
    if end <= start:
        raise ValueError("国考截止时间必须晚于开始时间")
    return start, end


def _exam_start(text: str, label: str) -> datetime | None:
    match = re.search(
        label + r"时间为?[：:]?(?P<year>\d{4})年(?P<month>\d{1,2})月"
        r"(?P<day>\d{1,2})日(?P<period>上午|下午)?(?P<hour>\d{1,2}):(?P<minute>\d{2})",
        text,
    )
    if not match:
        return None
    values = {key: int(value) for key, value in match.groupdict().items() if key != "period"}
    if match["period"] == "下午" and values["hour"] < 12:
        values["hour"] += 12
    return datetime(**values, tzinfo=CHINA_TZ)


def is_primary_announcement(item: DiscoveredItem) -> bool:
    title = (item.title_hint or "").strip()
    return bool(re.search(r"\d{4}年度考试录用公务员公告$", title) and "补充" not in title)


class NationalCivilServiceAdapter:
    key = "national_civil_service"
    parser_version = "national-exam-json-v3"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.exam_id: str | None = None
        self.exam_year: int | None = None

    async def _get(self, url: str) -> httpx.Response:
        retry_statuses = {429, 500, 502, 503, 504}
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = await self.client.get(url)
                if response.status_code not in retry_statuses:
                    response.raise_for_status()
                    return response
                last_error = httpx.HTTPStatusError(
                    f"可重试的上游状态码: {response.status_code}",
                    request=response.request,
                    response=response,
                )
            except httpx.TransportError as exc:
                last_error = exc
            if attempt < 2:
                await asyncio.sleep((2, 5)[attempt])
        assert last_error is not None
        raise last_error

    async def _load_exam_metadata(self) -> None:
        response = await self._get(CONSTANTS_URL)
        exam_id = re.search(r'neu\.hb01Id=.*?:"([a-f0-9]+)"', response.text)
        year = re.search(r'neu\.aae001="(\d{4})"', response.text)
        if not exam_id or not year:
            raise ValueError("国家公务员专题常量结构发生变化")
        self.exam_id = exam_id.group(1)
        self.exam_year = int(year.group(1))

    async def discover(self, cursor: str | None = None) -> list[DiscoveredItem]:
        await self._load_exam_metadata()
        response = await self._get(HOME_API_TEMPLATE.format(exam_id=self.exam_id))
        payload = response.json()
        items: dict[str, DiscoveredItem] = {}
        cursor_value = int(cursor) if cursor else None
        for group in payload.get("articleGroupList", []):
            if group.get("title") not in ALLOWED_GROUPS:
                continue
            for article in group.get("articleList", []):
                published_millis = article.get("pstrtime")
                if cursor_value is not None and published_millis <= cursor_value:
                    continue
                article_id = article["id"]
                params = urlencode(
                    {
                        "ArticleId": article_id,
                        "id": article.get("parentColumnId") or "",
                        "eid": article.get("cmsArticleColumnId") or "",
                    }
                )
                items[article_id] = DiscoveredItem(
                    source_item_id=article_id,
                    url=f"{DETAIL_PAGE}?{params}",
                    title_hint=article.get("articleTitle"),
                    published_at_hint=_millis_to_datetime(published_millis),
                    cursor=str(published_millis) if published_millis else None,
                )
        def priority(item: DiscoveredItem) -> tuple[int, float]:
            published = item.published_at_hint or datetime.min.replace(tzinfo=UTC)
            return (0 if is_primary_announcement(item) else 1, -float(published.toordinal()))

        return sorted(items.values(), key=priority)

    async def fetch(self, item: DiscoveredItem) -> RawPayload:
        response = await self._get(
            ARTICLE_API_TEMPLATE.format(article_id=item.source_item_id)
        )
        return RawPayload(
            source_item_id=item.source_item_id,
            source_url=item.url,
            canonical_url=item.url,
            fetched_at=datetime.now(UTC),
            http_status=response.status_code,
            content_type=response.headers.get("content-type"),
            body=response.content,
            etag=response.headers.get("etag"),
            last_modified=response.headers.get("last-modified"),
        )

    async def parse(self, payload: RawPayload) -> ParsedRecruitment:
        data = json.loads(payload.body)
        article = data["article"]
        title = article["articleTitle"].strip()
        published_at = _millis_to_datetime(article.get("ctime"))
        year_match = re.search(r"(20\d{2})年度", title)
        year = int(year_match.group(1)) if year_match else self.exam_year
        if year is None:
            raise ValueError("无法确定国考年度")
        text = _plain_text(article.get("content") or "").replace("：", ":")
        application_start, application_end = _application_window(text)
        event_type = _event_type(title)
        events = [
            ParsedEvent(
                source_event_id=payload.source_item_id,
                event_type=event_type,
                title=title,
                start_at=published_at,
                source_url=payload.source_url,
            )
        ]
        if application_start and application_end:
            events.append(
                ParsedEvent(
                    source_event_id=f"{payload.source_item_id}:application",
                    event_type="APPLICATION_WINDOW",
                    title=f"{year}年度国考报名",
                    start_at=application_start,
                    end_at=application_end,
                    source_url=payload.source_url,
                )
            )
        for kind, label, suffix in (
            ("PAYMENT", "报名确认及缴费", "缴费"),
            ("ADMISSION_TICKET", "打印准考证", "打印准考证"),
        ):
            match = re.search(WINDOW + r"(?=[^。；]{0,32}" + suffix + ")", text)
            if match:
                start, end = _window_dates(match)
                events.append(ParsedEvent(
                    source_event_id=f"{payload.source_item_id}:{kind.lower()}",
                    event_type=kind, title=f"{year}年度国考{label}", start_at=start,
                    end_at=end, source_url=payload.source_url,
                ))
        for kind, label, key in (
            ("WRITTEN_EXAM", "公共科目笔试", "written-exam"),
            ("WRITTEN_EXAM", "专业科目笔试", "professional-exam"),
            ("INTERVIEW", "面试", "interview"),
        ):
            start = _exam_start(text, label)
            if start:
                events.append(ParsedEvent(
                    source_event_id=f"{payload.source_item_id}:{key}",
                    event_type=kind, title=title if kind == "INTERVIEW" else f"{year}年度国考{label}",
                    start_at=start, source_url=payload.source_url,
                ))
        status = effective_status(
            _status_for_event(event_type), application_start, application_end, datetime.now(CHINA_TZ)
        )
        return ParsedRecruitment(
            source_item_id=payload.source_item_id,
            source_batch_id=f"national-civil-service-{year}",
            title=f"中央机关及其直属机构{year}年度考试录用公务员",
            organization_name="国家公务员局",
            organization_type="GOVERNMENT",
            organization_official_url="http://www.scs.gov.cn/",
            recruitment_type=RecruitmentType.CIVIL_SERVICE_NATIONAL,
            audience_type="PUBLIC",
            year=year,
            publish_at=published_at,
            application_start_at=application_start,
            application_end_at=application_end,
            status=status,
            source_url=f"http://bm.scs.gov.cn/kl{year}",
            events=events,
        )
