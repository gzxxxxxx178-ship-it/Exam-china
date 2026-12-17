"""Public full-time vacancies on additional university recruitment boards."""
import json
import re
from datetime import datetime
from urllib.parse import urljoin

from app.crawlers.base import DiscoveredItem, SourceAccessBlockedError
from app.crawlers.campus_soe import CampusJobs, _category, _posting
from app.crawlers.job_tables import identity
from app.crawlers.official_jobs import BEIJING
from app.domain.enums import RecruitmentType


# CUHK's public results have no ownership field. Only exact recognized names qualify.
BOARD_EMPLOYERS = {
    RecruitmentType.SOE_LOCAL: {
        "广州开发区投资集团有限公司", "广东省旅游控股集团有限公司", "广州建筑集团", "广州市建筑集团有限公司",
        "深圳市投资控股有限公司", "深圳市地铁集团有限公司", "深圳能源集团股份有限公司",
        "广州地铁集团有限公司", "广东省交通集团有限公司", "广州越秀集团股份有限公司",
    },
    RecruitmentType.SOE_CENTRAL: {
        "招商金科", "中国长城资管深圳分公司", "中核集团", "中信期货有限公司", "五矿期货",
        "中国长城资产管理股份有限公司", "中国诚通控股集团有限公司", "中国核工业集团有限公司",
        "中信证券股份有限公司", "招商证券股份有限公司", "中国南方电网有限责任公司",
    },
}


class BoardJobs(CampusJobs):
    parser_version = "university-board-v1"
    shared_posting_url = True

    async def discover(self, cursor=None):
        index = self.feed.index
        page = await self._page(index)
        records = self._html(page) if self.key == "cuhk_soe" else self._search(page)
        selected = {}
        async for job, url in records:
            if job["title"] == job["employer"] or re.search(r"校招.*补录中|、.+等$", job["title"]):
                continue
            # A multi-year portal expiry is not evidence of current recruitment.
            if (datetime.fromisoformat(job["end"]) - datetime.fromisoformat(job["published"])).days > 550:
                continue
            signature = job["employer"], job["title"], job["education"], job["end"][:10]
            if signature in self.known:
                continue
            previous = selected.get(signature)
            if not previous or self._priority(job) < self._priority(previous[0]):
                selected[signature] = job, url
        self.jobs = {job["id"]: job for job, _ in selected.values()}
        return [DiscoveredItem(source_item_id=job["id"], url=url, title_hint=job["title"])
                for job, url in selected.values()]

    async def _html(self, page):
        index = self.feed.index
        for number in range(1, 17):
            if self.should_stop and self.should_stop():
                break
            nodes = page.css(".sousuo_list_xx")
            if not nodes:
                raise ValueError("未识别公开职位列表")
            for node in nodes:
                container = node.parent
                employer = container.css_first(".sousuo_list_com")
                title = node.css_first('a[href^="/job/view/id/"]')
                meta = node.css_first(".mt10.mb10")
                if not (title and employer and meta):
                    continue
                unit = employer.text(strip=True)
                category = next((c for c, names in BOARD_EMPLOYERS.items() if unit in names), None)
                path = title.attributes["href"]
                fields = meta.text(strip=True).split("｜")
                if not category or not re.fullmatch(r"/job/view/id/\d+", path) or len(fields) != 3 or fields[1] != "全职":
                    continue
                dates = re.search(r"发布时间：(\d{4}-\d\d-\d\d)结束时间：(\d{4}-\d\d-\d\d)",
                                  re.sub(r"\s+", "", container.text(strip=True)))
                if not dates:
                    continue
                url = urljoin(index, path)
                job = _posting(dict(dwmc=unit, zwmc=title.text(strip=True), zpxxbh=identity(url)[:32],
                                    fbsj=dates[1], tdjzrq=dates[2], zpdxdm="1"),
                               datetime.now(BEIJING), category=category)
                if job:
                    job["education"] = fields[2] or None
                    job["location"] = re.sub(r"\s*-\s*", "", fields[0])
                    yield job, url
            next_path = f"/job/search?domain=careercuhk&page={number + 1}"
            if number == 16 or not page.css_first(f'a[href="{next_path}"]'):
                break
            page = await self._page(urljoin(index, next_path))

    async def _search(self, page):
        if "/zpxx/search/" not in page.html or not page.css_first('[name="xzyj"]'):
            raise ValueError("未识别公开全职招聘列表或单位性质")
        for number in range(1, 5):
            if self.should_stop and self.should_stop():
                break
            url = urljoin(self.feed.index, f"search/zpxx/{number}/50")
            payload = json.loads(await self._read(url, self.page_limit, form={"xzyj": "31"}))
            if payload.get("code") in (401, 403, 429):
                raise SourceAccessBlockedError("公开栏目限制访问，已暂停")
            data = payload.get("data") or {}
            if payload.get("code") != 200 or data.get("pageNum") != number or not isinstance(data.get("list"), list):
                raise ValueError("公开职位列表格式或页码异常")
            for row in data["list"]:
                key = str(row.get("zpxxid", ""))
                employer = (row.get("dwmc") or "").strip()
                names = [name.strip() for name in (row.get("zwmcs") or "").split(",") if name.strip()]
                category = _category({"dwxzdm": row.get("xzyj")}, employer)
                if not category or row.get("xzyjmc") != "国有企业" or not re.fullmatch(r"\d{1,24}", key):
                    continue
                if len(names) != row.get("zws") or row.get("xxlb") != "zpxx":
                    continue
                link = urljoin(self.feed.index, "view/zpxx/" + key)
                for name in names:
                    job = _posting(dict(dwmc=employer, zwmc=name, zpzt=row.get("zpzt"),
                                        zpxxbh=identity(key, name)[:32], fbsj=row.get("fbrq"),
                                        tdjzrq=row.get("zpjzrq"), zpdxdm="1"),
                                   datetime.now(BEIJING), category=category)
                    if job:
                        count = row.get("xqrs")
                        if len(names) == 1 and isinstance(count, int) and 0 < count < 999:
                            job["count"] = count
                        yield job, link
            if number >= data["pages"]:
                break
