"""Import a single user-provided recruitment batch from a local XLSX file."""
import hashlib
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import Settings
from app.db.models import Organization, Position, RecruitmentBatch, SourceRegistry
from app.domain.enums import RecruitmentStatus, RecruitmentType
from app.domain.status import effective_status
from app.importers.national_exam_positions import store_workbook, sync_positions

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
BEIJING = ZoneInfo("Asia/Shanghai")
REQUIRED = ("职位代码", "岗位名称", "单位", "工作地点")
FIELDS = {
    "职位代码": "position_code", "岗位名称": "title", "单位": "employer_name",
    "招录人数": "headcount", "学历": "education", "学位": "degree", "专业": "majors_raw",
    "政治面貌": "political_status", "基层工作年限": "work_experience", "毕业年度": "graduate_year",
    "用人司局": "department", "职位简介": "description", "咨询电话": "contact_phone",
    "备注": "other_requirements",
}
ALIASES = {
    "岗位代码": "职位代码", "岗位编号": "职位代码", "职位名称": "岗位名称", "招考职位": "岗位名称",
    "招聘岗位": "岗位名称", "招聘单位": "单位", "单位名称": "单位", "部门名称": "单位",
    "招考人数": "招录人数", "招聘人数": "招录人数", "计划人数": "招录人数",
    "学历要求": "学历", "专业要求": "专业", "联系电话": "咨询电话", "其他要求": "备注",
}


class LocalBatch(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    year: int = Field(ge=2000, le=2200)
    category: RecruitmentType
    url: HttpUrl | None = None
    start: datetime | None = None
    end: datetime | None = None

    @model_validator(mode="after")
    def validate_batch(self):
        if self.category in (RecruitmentType.CIVIL_SERVICE_NATIONAL, RecruitmentType.SOE_DIRECTORY):
            raise ValueError("该类别不支持手工岗位表")
        if self.url and (self.url.username or self.url.password):
            raise ValueError("来源链接不能包含登录信息")
        for field in ("start", "end"):
            value = getattr(self, field)
            if value and value.tzinfo is None:
                setattr(self, field, value.replace(tzinfo=BEIJING))
        if self.start and self.end and self.end <= self.start:
            raise ValueError("报名截止时间必须晚于开始时间")
        return self

    @property
    def key(self) -> str:
        identity = f"{self.category}:{self.year}:{self.title}"
        return "manual-" + hashlib.sha256(identity.encode()).hexdigest()


def template() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "岗位表"
    sheet.freeze_panes = "B2"
    columns = [*REQUIRED, *(k for k in FIELDS if k not in REQUIRED)]
    for index, name in enumerate(columns, 1):
        column = sheet.column_dimensions[get_column_letter(index)]
        column.width = 24 if name in ("岗位名称", "单位", "专业", "工作地点") else 17
        if name in ("职位代码", "咨询电话"):
            column.number_format = "@"
        cell = sheet.cell(1, index, name)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1659B5" if name in REQUIRED else "536781")
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def read_rows(path: Path) -> list[tuple[dict, str]]:
    with ZipFile(path) as archive:
        if len(archive.infolist()) > 2000 or sum(i.file_size for i in archive.infolist()) > 80 * 1024**2:
            raise ValueError("表格解压后过大，请拆分文件")
    # Close the OS handle even when validation stops openpyxl's row iterator early.
    with path.open("rb") as stream:
        return _read_sheet(stream)


def _read_sheet(stream) -> list[tuple[dict, str]]:
    book = load_workbook(stream, read_only=True, data_only=False, keep_links=False)
    try:
        if len(book.worksheets) != 1:
            raise ValueError("每次只导入一个工作表，请将目标工作表另存为单独文件")
        sheet = book.worksheets[0]
        if (sheet.max_column or 0) > 100 or (sheet.max_row or 0) > 50001:
            raise ValueError("每个文件最多支持 100 列、50000 个岗位")
        rows = sheet.iter_rows()
        names = [str(c.value or "").strip() for c in next(rows, ())]
        headers = [ALIASES.get(name, name) for name in names]
        missing = [name for name in REQUIRED if name not in headers]
        if missing:
            raise ValueError("首行缺少必填列：" + "、".join(missing))
        for name in (*FIELDS, "工作地点"):
            if headers.count(name) > 1:
                raise ValueError(f"列名重复：{name}")
        result = []
        seen = set()
        for number, cells in enumerate(rows, 2):
            if number > 50001 or len(cells) > 100:
                raise ValueError("每个文件最多支持 100 列、50000 个岗位")
            if all(c.value is None for c in cells):
                continue
            row = {}
            for name, cell in zip(headers, cells):
                if name not in FIELDS and name != "工作地点":
                    continue
                if cell.data_type in ("f", "e"):
                    raise ValueError(f"第 {number} 行「{name}」有公式或错误，请先粘贴为值")
                row[name] = str(cell.value).strip() if cell.value is not None else ""
            for name in REQUIRED:
                if not row.get(name):
                    raise ValueError(f"第 {number} 行「{name}」不能为空")
            code = row["职位代码"]
            if len(code) > 100 or code in seen:
                raise ValueError(f"第 {number} 行职位代码重复或过长：{code[:100]}")
            seen.add(code)
            values = {attr: row.get(header) or None for header, attr in FIELDS.items()}
            count = row.get("招录人数")
            if count:
                if not count.isdecimal() or len(count) > 9 or int(count) < 1:
                    raise ValueError(f"第 {number} 行招录人数须为正整数或留空")
                values["headcount"] = int(count)
            values["source_position_id"] = code
            result.append((values, row["工作地点"]))
        if not result:
            raise ValueError("表格没有岗位数据，请在表头下填入岗位")
        return result
    finally:
        book.close()


def import_local_workbook(
    session: Session, settings: Settings, path: Path, metadata: LocalBatch, *, dry_run: bool
) -> dict:
    rows = read_rows(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    key = f"local_{metadata.category.value.lower()}"
    source = session.scalar(select(SourceRegistry).where(SourceRegistry.key == key))
    batch = None
    if source:
        batch = session.scalar(
            select(RecruitmentBatch).where(
                RecruitmentBatch.source_id == source.id,
                RecruitmentBatch.source_batch_id == metadata.key,
            ).options(selectinload(RecruitmentBatch.positions).selectinload(Position.locations))
        )
    created = batch is None
    start = metadata.start or (batch.application_start_at if batch else None)
    end = metadata.end or (batch.application_end_at if batch else None)
    if start and end and end <= start:
        raise ValueError("与已有报名窗口冲突，请同时填写开始和截止时间")
    now = datetime.now(UTC)
    if not dry_run:
        if not source:
            names = {
                RecruitmentType.CIVIL_SERVICE_PROVINCE: "省考",
                RecruitmentType.PUBLIC_INSTITUTION: "事业单位",
                RecruitmentType.SOE_CENTRAL: "其他央企",
                RecruitmentType.SOE_LOCAL: "地方国企",
                RecruitmentType.SOE_STATE_GRID: "国家电网体系",
            }
            source = SourceRegistry(
                key=key, name=names[metadata.category] + " · 本地导入", category=metadata.category,
                base_url="local-import://" + key, authority_level="MANUAL",
                adapter_key="local_workbook", enabled=False,
                crawl_policy={"access_note": "个人导入的 Excel 岗位表，不参与自动采集。"},
            )
            session.add(source)
            session.flush()
        if not batch:
            batch = RecruitmentBatch(
                organization=Organization(canonical_name=metadata.title, organization_type="MANUAL"),
                source_id=source.id, source_batch_id=metadata.key, title=metadata.title,
                year=metadata.year, recruitment_type=metadata.category, first_seen_at=now,
                source_url=f"local-import://{key}/{path.name}",
            )
            session.add(batch)
        if metadata.url:
            batch.source_url = str(metadata.url)
        batch.application_start_at, batch.application_end_at = start, end
        batch.status = effective_status(RecruitmentStatus.UNKNOWN, start, end, now)
        batch.content_hash = digest
        batch.last_seen_at = now
        store_workbook(session, settings, source, path, digest, "local-workbook-v1", XLSX)
    counts = sync_positions(session, batch, rows, dry_run)
    if not dry_run:
        session.commit()
    numbers = [values["headcount"] for values, _ in rows]
    return {
        "source": key, "title": metadata.title, "year": metadata.year, "created_batch": created,
        "dry_run": dry_run, "sha256": digest, "positions": len(rows),
        "headcount": sum(numbers) if None not in numbers else None,
        **counts,
    }
