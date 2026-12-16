"""Incremental collection from public, server-rendered Fenbi job tables.

Follow only the links in the public directory. One page per province per pass,
rotating batches and districts before revisiting the same district's next page.
"""
import json
import re
import time
from datetime import UTC, datetime, timedelta

import httpx

from app.crawlers.base import DiscoveredItem, ParsedLocation, ParsedPosition, ParsedRecruitment, RawPayload
from app.crawlers.official_jobs import BEIJING, FEEDS, Feed, OfficialJobs, UnsupportedNotice
from app.domain.enums import LocationPrecision, RecruitmentStatus, RecruitmentType
from app.importers.national_exam_positions import PROVINCE_CODES


SITE = "https://www.fenbi.com"
CATALOGS = {
    "directory_exam": ("1", "各省公务员", RecruitmentType.CIVIL_SERVICE_PROVINCE),
    "directory_institution": ("4", "事业单位", RecruitmentType.PUBLIC_INSTITUTION),
    "directory_soe": ("9", "国企", RecruitmentType.SOE_DIRECTORY),
}
DIRECTORIES = {
    key: Feed(f"{SITE}/page/positions-exams/{kind}", "", f"粉笔 · {label}职位库", category)
    for key, (kind, label, category) in CATALOGS.items()
}
PROVINCES = {
    re.sub(r"维吾尔自治区|壮族自治区|回族自治区|自治区|省|市", "", name): name
    for name, code in PROVINCE_CODES.items() if code < "710000"
}


def _notice_key(title):
    return re.sub(r"\s+", "", title).removesuffix("公告").removesuffix("的")


def _year(title, fallback):
    match = re.search(r"(20\d{2})(?:[年届]|校园招聘)", title)
    return int(match[1]) if match else fallback


def _anchors(page, pattern):
    for node in page.css("a[href]"):
        path = node.attributes.get("href") or ""
        if re.fullmatch(pattern, path):
            yield node.text(strip=True), path


def _location(text):
    words = text.split()
    if not words:
        return "未注明"
    province = PROVINCES.get(words[0])
    if province:
        rest = "".join(words[1:]).removeprefix(province)
        return province + rest
    return text


def _priority(kind, province, title):
    """Directory type is a lead, not proof of public employment or ownership."""
    if re.search("劳务派遣|实习|见习|志愿者|拟聘|物业公司|村级后备|外包|编外|退役军人专场", title):
        return 0
    if kind == "4":
        if "企事业" in title or "有限公司" in title:
            return 0
        if "事业单位" in title:
            return 4
        return 2 if re.search("医院|研究院|学院|大学|学校|研究所|科学院|教师|卫生健康|疾控|博物馆|教育体育局", title) else 0
    if re.search("市属国|省属国|国有企业|国资委|中央企业", title):
        return 6 if province in title else 5
    if not re.search("集团|公司|铁路|国网|银行|烟草|联通|电信|移动|地铁|邮政|水务|交投|城投|中铁|中汽中心|中远海运", title):
        return 0
    return 4 if province in title else 2


def _table_rows(page):
    jobs = {}
    for table in page.css("table"):
        headers = [cell.text(strip=True) for cell in table.css("th")]
        if not {"部门名称", "职位名称", "工作地点", "招考人数"}.issubset(headers):
            continue
        for row in table.css("tr"):
            cells = row.css("td")
            if not cells:
                continue
            link = next(_anchors(row, r"/page/position-detail/\d+"), None)
            if not link or len(cells) != len(headers):
                continue
            key = link[1].rsplit("/", 1)[1]
            values = dict(zip(headers, [x.text(strip=True) for x in cells]))
            if not values["职位名称"]:
                continue
            jobs[key] = {name: values.get(name, "") for name in (
                "部门名称", "职位名称", "职位代码", "招考人数", "专业", "学历", "工作地点"
            )}
    if not jobs:
        raise UnsupportedNotice("未发现可识别的职位明细")
    return jobs


class DirectoryJobs(OfficialJobs):
    parser_version = "directory-v1"
    page_limit = 5 * 1024**2

    def __init__(self, client: httpx.AsyncClient, key: str):
        super().__init__(client, key, DIRECTORIES[key])
        # Also leave a gap when the scheduler switches catalogs on the same site.
        self._last_request = time.monotonic()
        self.kind = CATALOGS[key][0]
        self.state = {}
        self.cycle = datetime.now(BEIJING)
        self.official_exams = set()
        self.official_notices = set()

    def prefer_official(self, batches):
        """Skip only batches with imported official positions. A configured feed can be offline."""
        for key, year, title in batches:
            category = FEEDS[key].category
            if self.kind == "1" and category == RecruitmentType.CIVIL_SERVICE_PROVINCE:
                self.official_exams.add((FEEDS[key].region, year))
            elif category == self.feed.category or (
                self.kind == "9" and category in (RecruitmentType.SOE_CENTRAL, RecruitmentType.SOE_LOCAL)
            ):
                self.official_notices.add((_notice_key(title), year))

    async def discover(self, cursor=None):
        page = await self._page(self.feed.index)
        entries = {}
        if self.kind == "1":
            for name, path in _anchors(page, r"/page/positions-exams/1/\d+"):
                match = re.fullmatch(r"(20\d\d)年(.+?)(省考|市考|区考)", name)
                if not match or match[2] not in PROVINCES:
                    continue
                year, province = int(match[1]), match[2]
                if year < self.cycle.year - 1:
                    continue
                entries.setdefault(province, []).append((year, name, path))
        else:
            for name, path in _anchors(page, rf"/page/positions-exams/{self.kind}\?region=\d+&year=\d+"):
                match = re.fullmatch(r"(20\d\d)(.+?)(事业单位|国企)职位表", name)
                if match and match[2] in PROVINCES and abs(int(match[1]) - self.cycle.year) <= 1:
                    entries.setdefault(match[2], []).append((int(match[1]), name, path))
        self.entries = {}
        items = []
        for province, choices in entries.items():
            years = {c[0] for c in choices}
            year = max(years)
            if self.kind != "1" and len(years) > 1:
                # Campus recruiting can open next year's directory early. Keep
                # current-year coverage while checking the other year every third pass.
                visits = self.state.get("regions", {}).get(province, {}).get("visits", 0)
                ranked = sorted(years, key=lambda y: (abs(y - self.cycle.year), -y))
                year = ranked[1] if visits % 3 == 2 else ranked[0]
            if (PROVINCES[province], year) in self.official_exams:
                continue
            choices = [c for c in choices if c[0] == year]
            self.entries[province] = choices
            items.append(DiscoveredItem(
                source_item_id=province, title_hint=choices[0][1], url=SITE + choices[0][2]
            ))
        # Smaller --max-items runs also rotate across provinces.
        for i, item in enumerate(items):
            if item.source_item_id == self.state.get("last"):
                return items[i + 1:] + items[:i + 1]
        return items

    async def _topics(self, province, record):
        choices = self.entries[province]
        if self.kind == "1":
            return [[name, path] for _, name, path in choices]
        path = choices[0][2]
        if record.get("index") == path and record.get("expires", 0) > self.cycle.timestamp():
            return record["topics"]
        page = await self._page(SITE + path)
        choices = list(_anchors(page, rf"/page/positions-exams/{self.kind}/\d+"))
        scored = [(title, link, _priority(self.kind, province, title)) for title, link in choices]
        topics = [[t, u] for t, u, score in sorted(scored, key=lambda x: -x[2]) if score]
        if not topics:
            raise UnsupportedNotice("当年目录暂无符合条件的招聘批次")
        record.update(index=path, topics=topics, expires=(self.cycle + timedelta(days=1)).timestamp())
        return topics

    async def _fetch_region(self, province, record):
        topics = await self._topics(province, record)
        year = self.entries[province][0][0]
        topics = [(t, u) for t, u in topics if (_notice_key(t), _year(t, year)) not in self.official_notices]
        if not topics:
            raise UnsupportedNotice("本页批次已从官方来源收录")
        active = record.setdefault("batches", {})
        valid = {path for _, path in topics}
        for old in set(active) - valid:
            del active[old]
        # Choose least recently visited batch, including newly added batches.
        title, path = min(topics, key=lambda pair: active.get(pair[1], {}).get("seen", 0))
        progress = active.setdefault(path, {})
        progress["seen"] = self.cycle.timestamp()
        exam = path.rsplit("/", 1)[1]
        if progress.get("expires", 0) < self.cycle.timestamp():
            page = await self._page(SITE + path)
            # Some joint exams use a different table category under the same exam id.
            section = "(?:4|16)" if self.kind == "4" else self.kind
            links = list(_anchors(page, rf"/page/positions/{section}/{exam}\?region=\d+"))
            if self.kind != "1":
                region = re.search(r"region=(\d+)", record["index"])[1]
                matching = [(name, href) for name, href in links
                            if href.endswith("region=" + region) or name.startswith(province)]
                # Municipal and county-level lists often omit a province-level link.
                # Never infer a job's location from the directory province.
                if matching:
                    links = matching
                elif not links:
                    links = list(_anchors(page, rf"/page/positions/{section}/{exam}\?department=[^&]+"))[:25]
            if not links:
                raise UnsupportedNotice(f"无对应地区的公开职位表：{title[:60]}")
            progress.update(areas=list(dict.fromkeys(u for _, u in links)),
                            expires=(self.cycle + timedelta(days=3)).timestamp())
        areas = progress["areas"]
        index = progress.get("index", 0) % len(areas)
        progress["index"] = (index + 1) % len(areas)
        area = areas[index]
        pages = progress.setdefault("pages", {})
        current = pages.get(area, area)
        table = await self._page(SITE + current)
        jobs = _table_rows(table)
        page_no = int(current.split("&page=")[1]) if "&page=" in current else 1
        next_page = area + "&page=" + str(page_no + 1)
        if any(_anchors(table, re.escape(next_page))):
            pages[area] = next_page
        else:
            pages.pop(area, None)
        data = {"jobs": jobs, "title": title, "year": _year(title, year), "path": path}
        return RawPayload(
            source_item_id=f"{exam}-{province}-{page_no}",
            source_url=SITE + path, canonical_url=SITE + current, fetched_at=datetime.now(UTC),
            http_status=200, content_type="application/json",
            body=json.dumps(data, sort_keys=True, ensure_ascii=False).encode(),
        )

    async def fetch(self, item):
        province = item.source_item_id
        region = self.state.setdefault("regions", {}).setdefault(province, {})
        region["visits"] = region.get("visits", 0) + 1
        year = str(self.entries[province][0][0])
        years = region.setdefault("years", {})
        for old in list(years):
            if int(old) < self.cycle.year - 1:
                del years[old]
        record = years.setdefault(year, {})
        self.state["last"] = province
        try:
            return await self._fetch_region(province, record)
        except (ValueError, httpx.HTTPError) as exc:
            raise UnsupportedNotice(f"{province}：{str(exc)[:120]}") from exc

    async def parse(self, payload):
        data = json.loads(payload.body)
        positions = []
        for key, row in data["jobs"].items():
            count = row["招考人数"]
            address = _location(row["工作地点"])
            employer, _, department = row["部门名称"].lstrip("> ").partition(">")
            positions.append(ParsedPosition(
                source_position_id=f"fenbi-{key}", position_code=row["职位代码"] or None,
                title=row["职位名称"], employer_name=employer.strip() or None,
                department=department.strip() or None,
                headcount=int(count) if count.isdecimal() and len(count) < 9 else None,
                majors_raw=row["专业"] or None, education=row["学历"] or None,
                other_requirements="第三方职位目录，资格、单位性质及报名时间请核对招聘单位原文。",
                work_locations=[ParsedLocation(raw_text=address, precision=LocationPrecision.UNKNOWN,
                                               confidence=0.8)],
            ))
        return ParsedRecruitment(
            source_item_id=payload.source_item_id,
            source_batch_id=f"fenbi-{self.kind}-{data['path'].rsplit('/', 1)[1]}",
            title=data["title"], organization_name=self.feed.organization,
            organization_type="DIRECTORY", recruitment_type=self.feed.category,
            source_url=payload.source_url, year=data["year"], status=RecruitmentStatus.UNKNOWN,
            positions=positions,
        )
