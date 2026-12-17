"""Job tables published by municipal education, health and state asset departments."""
import re
from io import BytesIO
from itertools import islice
from xml.etree.ElementTree import ParseError
from zipfile import ZipFile

import xlrd
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring
from openpyxl.utils.cell import range_boundaries

from app.crawlers.base import ParsedLocation, ParsedPosition
from app.crawlers.job_tables import _sheets, _text, identity
from app.domain.enums import LocationPrecision


def school_rows(data):
    """Expand actual vertical merges only. Never copy conditions into unrelated blank cells."""
    if data.startswith(b"PK"):
        # _sheets applies the archive size and width bounds before opening the sheet.
        for _, records in _sheets(data):
            with ZipFile(BytesIO(data)) as archive:
                paths = [p for p in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+.xml", p)]
                if len(paths) != 1:
                    raise ValueError("教师岗位表须为单工作表")
                try:
                    root = fromstring(archive.read(paths[0]), forbid_dtd=True)
                except (ParseError, DefusedXmlException) as exc:
                    raise ValueError("无法解析教师岗位表") from exc
                merges = []
                for node in root.findall("./{*}mergeCells/{*}mergeCell"):
                    left, top, right, bottom = range_boundaries(node.get("ref", ""))
                    if None in (left, top, right, bottom):
                        raise ValueError("无效的合并单元格范围")
                    if left == right:
                        merges.append((top - 1, bottom, left - 1))
            yield from _expand(records, merges)
    else:
        with xlrd.open_workbook(file_contents=data, formatting_info=True, on_demand=True) as book:
            if book.nsheets != 1:
                raise ValueError("教师岗位表须为单工作表")
            sheet = book.sheet_by_index(0)
            merges = [(top, bottom, left) for top, bottom, left, right in sheet.merged_cells if left + 1 == right]
            yield from _expand((sheet.row_values(i) for i in range(sheet.nrows)), merges)


def _expand(records, merges):
    spans = {(top, col): bottom for top, bottom, col in merges}
    carry = {}
    for index, cells in enumerate(records):
        if index >= 10000 or len(cells) > 160:
            raise ValueError("教师岗位表超出解析范围")
        line = list(cells)
        for col, value in enumerate(line):
            if (index, col) in spans:
                carry[col] = spans[index, col], value
            elif col in carry and index < carry[col][0] and not value:
                line[col] = carry[col][1]
        yield line


def doctor_positions(key, data, region):
    for _, rows in _sheets(data):
        heads = []
        for row in islice(rows, 50000):
            values = [_text(v) for v in row]
            if not heads:
                labels = [re.sub(r"\s+", "", v) for v in values]
                if {"主管部门（企业）名称", "单位（岗位）名称", "单位（岗位）代码", "招聘人数"} <= set(labels):
                    heads = labels
                continue
            fields = dict(zip(heads, values))
            parent = fields.get("主管部门（企业）名称", "")
            name = fields.get("单位（岗位）名称", "")
            code = fields.get("单位（岗位）代码", "")
            count = fields.get("招聘人数", "")
            if not (name and parent and code and count.isdecimal() and int(count) > 0):
                continue
            company = re.fullmatch(r"(.+?有限公司)\s*[-—]?\s*(.+)", name)
            if key == "yancheng_companies":
                if not (parent.endswith("有限公司") and company):
                    continue
                unit, title = company.groups()
            else:
                if company or fields.get("经费类型") not in {"全额拨款", "差额拨款"}:
                    continue
                unit, title = name, fields.get("岗位类别")
            if not title:
                continue
            yield ParsedPosition(
                source_position_id=identity(parent, code), employer_name=unit, title=title, position_code=code,
                department=parent, headcount=int(count), description=fields.get("岗位职责和目标任务"),
                education=fields.get("学历学位"), majors_raw=fields.get("专业"),
                other_requirements=fields.get("备注") or None,
                work_locations=[ParsedLocation(raw_text=region + "（招录范围）",
                                               precision=LocationPrecision.UNKNOWN, confidence=0.8)],
            )
