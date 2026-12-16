from collections.abc import Iterable, Iterator
from datetime import datetime
from tempfile import SpooledTemporaryFile
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.db.models import Position
from app.domain.enums import LocationType
from app.domain.status import effective_status

BEIJING = ZoneInfo("Asia/Shanghai")
LABELS = {
    "UNKNOWN": "待核实", "UPCOMING": "即将报名", "OPEN": "正在报名", "CLOSED": "报名截止",
    "EXAM": "考试阶段", "INTERVIEW": "面试阶段", "RESULT": "录用公示",
    "FINISHED": "已结束", "CANCELLED": "已取消",
}
COLUMNS = [
    ("年度", 9), ("岗位名称", 32), ("职位代码", 20), ("单位", 32), ("用人司局", 24),
    ("工作地点", 24), ("招录人数", 12), ("学历", 21), ("学位", 16), ("专业", 46),
    ("政治面貌", 18), ("基层工作年限", 18), ("基层项目经历", 20), ("身份及其他要求", 48),
    ("报名状态", 14), ("报名开始（北京时间）", 24), ("报名截止（北京时间）", 24),
    ("咨询电话", 24), ("单位网站", 32), ("批次", 38), ("来源", 48), ("收藏", 10),
]


def _local(value):
    return value.astimezone(BEIJING).replace(tzinfo=None) if value else None


def _row(job: Position, now: datetime) -> tuple:
    b = job.batch
    status = effective_status(b.status, b.application_start_at, b.application_end_at, now)
    return (
        b.year, job.title, job.position_code, job.employer_name or b.organization.canonical_name,
        job.department, "、".join(loc.raw_text for loc in job.locations
                                if loc.location_type == LocationType.WORK_LOCATION),
        job.headcount, job.education, job.degree, job.majors_raw, job.political_status,
        job.work_experience, job.service_project_experience, job.other_requirements,
        LABELS[status], _local(b.application_start_at), _local(b.application_end_at),
        job.contact_phone, job.department_website, b.title, job.listing_url,
        "是" if job.is_favorite else "否",
    )


def export_positions(items: Iterable[Position], now: datetime) -> Iterator[bytes]:
    book = Workbook(write_only=True)
    sheet = book.create_sheet("岗位查询")
    sheet.freeze_panes = "B2"
    header = []
    for i, (name, width) in enumerate(COLUMNS, 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
        cell = WriteOnlyCell(sheet, value=name)
        cell.fill = PatternFill("solid", fgColor="1659B5")
        cell.font = Font(color="FFFFFF", bold=True)
        header.append(cell)
    sheet.append(header)
    count = 1
    alignment = Alignment(vertical="top", wrap_text=True)
    for job in items:
        row = []
        for value in _row(job, now):
            cell = WriteOnlyCell(sheet)
            if isinstance(value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell.data_type = "s"  # 导入的原文和带前导零的代码始终按文本处理
            else:
                cell.value = value
            if isinstance(value, datetime):
                if value.microsecond == 999999:
                    cell.value = value.date()
                    cell.number_format = "yyyy-mm-dd"
                else:
                    cell.number_format = "yyyy-mm-dd hh:mm"
            cell.alignment = alignment
            row.append(cell)
        sheet.append(row)
        count += 1
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{count}"
    with SpooledTemporaryFile(max_size=4 * 1024 * 1024) as output:
        book.save(output)
        output.seek(0)
        while chunk := output.read(65536):
            yield chunk
