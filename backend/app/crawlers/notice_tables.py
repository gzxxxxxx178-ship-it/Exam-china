"""Read structured job rows published directly in Fujian HR notices."""
import re

from selectolax.parser import HTMLParser

from app.crawlers.base import ParsedLocation, ParsedPosition
from app.crawlers.job_tables import identity
from app.domain.enums import LocationPrecision

TITLES = ("招聘岗位", "岗位名称", "岗位", "需求岗位", "拟聘岗位", "招聘岗位及代码")
COUNTS = ("招聘人数", "人数", "拟招聘人数", "招收人数", "需求数", "数量", "需求人数")
MAJORS = ("专业", "专业要求", "需求专业", "学科或专业要求", "学科专业", "所学专业", "岗位要求",
          "专业需求", "需求学科专业", "需求学科或专业名称", "具体需求学科/专业")
EDUCATION = ("学历学位要求", "学历学位", "学位学历", "学历、学位", "学历、学位要求", "学历、资历要求",
             "学历要求", "学历")


def _rows(table):
    """Expand rowspans only within one table. Do not count merged totals as jobs."""
    spans = {}
    for tr in table.css("tr"):
        cells = tr.css("th,td")
        if not cells:
            continue
        row = {i: text for i, (remaining, text) in spans.items()}
        inherited = set(row)
        spans = {i: (n - 1, text) for i, (n, text) in spans.items() if n > 1}
        i = 0
        for cell in cells:
            while i in row:
                i += 1
            height = int(cell.attributes.get("rowspan") or 1)
            width = int(cell.attributes.get("colspan") or 1)
            if not (0 < height <= 5000 and 0 < width <= 100 and i + width <= 100):
                raise ValueError("网页岗位表跨行或跨列超出限制")
            text = re.sub(r"\s+", " ", cell.text(separator=" ", strip=True)).strip()
            for col in range(i, i + width):
                row[col] = text
                if height > 1:
                    spans[col] = (height - 1, text)
            i += width
        values = [row.get(j, "") for j in range(max(row) + 1)]
        yield values, inherited


def _job_rows(rows, headers):
    """A shared headcount denotes one job with alternate qualification paths."""
    count_col = next(i for i, label in enumerate(headers) if label in COUNTS)
    previous = None
    for cells, inherited in rows:
        if count_col in inherited:
            if not previous or len(previous) != len(cells):
                raise ValueError("人数合并区域缺少首行")
            for i, (old, new) in enumerate(zip(previous, cells)):
                if new and new != old:
                    previous[i] = " 或 ".join(filter(None, [old, new]))
        else:
            if previous:
                yield previous
            previous = cells
    if previous:
        yield previous


def parse_notice_tables(tables, title):
    employer = re.sub(r"20\d{2}年", "", title)
    employer = re.split(r"(?:公开)?招聘|(?:引进)?高层次", employer)[0]
    jobs = []
    for html in tables:
        rows = _rows(HTMLParser(html))
        headers = [re.sub(r"\s+", "", h) for h in next(rows, ([], set()))[0]]
        if "条件要求" in headers and "岗位名称" in headers:
            headers = [re.sub(r"\s+", "", h) for h in next(rows, ([], set()))[0]]
        by_department = headers == ["单位", "招聘人数", "需求专业", "政治面貌"]
        by_department |= {"需求专业", "部门", "招聘人数"} <= set(headers)
        by_department |= {"招聘院系", "需求专业", "数量"} <= set(headers)
        if not by_department and not all(set(headers).intersection(group) for group in (TITLES, COUNTS, MAJORS)):
            continue
        for cells in _job_rows(rows, headers):
            if not any(cells) or cells[0] in ("合计", "总计", "小计"):
                continue
            if len(cells) != len(headers):
                raise ValueError("网页岗位表列数不匹配")
            row = dict(zip(headers, cells))

            def value(keys):
                return next((row[k] for k in keys if row.get(k)), None)

            name, count, major = value(TITLES), value(COUNTS), value(MAJORS)
            if name in ("合计", "总计", "小计"):
                continue
            department = value(("部门", "单位", "招聘院系"))
            if department:
                department = re.split(r"\s*[（(]\s*https?://", department)[0]
            if by_department and department and not name:
                name = department + ("（教学科研）" if "教学科研" in title else "（高层次人才）")
            if not name or not count or not count.isdecimal() or not 0 < int(count) <= 50000:
                raise ValueError("网页岗位表缺少岗位名称或有效人数")
            unit = row.get("招聘单位") or employer
            code = row.get("岗位代码")
            serial = code or value(("序号", "岗位序号"))
            if serial and "部门" in row:
                serial = identity(serial, row["部门"], name)
            # Serial numbers may describe an entire department rather than a position.
            if serial and not code and ("需求学科专业" in row or {"单位", "学位", "岗位"} <= row.keys()):
                serial = identity(serial, name, major or "", row.get("学位", ""))
            other = [f"{k}：{v}" for k, v in row.items() if v and
                     k not in (*TITLES, *COUNTS, *MAJORS, *EDUCATION, "岗位代码", "招聘单位", "序号", "岗位序号")]
            other.append("长期招聘可能提前招满，请核实剩余名额和单位公告。")
            jobs.append(ParsedPosition(
                source_position_id=identity(unit, serial) if serial else identity(unit, name, major or ""),
                employer_name=unit, position_code=code, title=name, headcount=int(count),
                department=department, degree=value(("学位", "学位要求")), age_requirement=row.get("年龄要求"),
                education=value(EDUCATION), majors_raw=major, political_status=row.get("政治面貌"),
                other_requirements="\n".join(other),
                work_locations=[ParsedLocation(raw_text="福建省（招录范围）", precision=LocationPrecision.PROVINCE,
                                               confidence=0.8)],
            ))
    if not jobs:
        raise ValueError("未识别公告正文中的招聘岗位表")
    return jobs
