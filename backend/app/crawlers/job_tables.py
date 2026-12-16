"""Read the public Excel attachments and the China Chengtong HQ text format."""
import hashlib
import re
from io import BytesIO
from itertools import islice
from zipfile import ZipFile

import xlrd
from openpyxl import load_workbook

from app.crawlers.base import ParsedLocation, ParsedPosition
from app.domain.enums import LocationPrecision


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return re.sub(r"\s+", " ", str(value)).strip()


def _sheets(data: bytes):
    if data.startswith(b"PK"):
        with ZipFile(BytesIO(data)) as archive:
            if len(archive.infolist()) > 2000 or sum(f.file_size for f in archive.infolist()) > 80 * 1024**2:
                raise ValueError("职位表解压后过大")
        with BytesIO(data) as stream:
            book = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
            try:
                for sheet in book.worksheets:
                    if sheet.sheet_state == "visible":
                        # 有些官方表格把空白列的样式延伸到了第 257 列。
                        width = min(sheet.max_column or 160, 160)
                        yield sheet.title, sheet.iter_rows(max_col=width, values_only=True)
            finally:
                book.close()
    elif data.startswith(b"\xd0\xcf\x11\xe0"):
        with xlrd.open_workbook(file_contents=data, on_demand=True) as book:
            for sheet in book.sheets():
                if not sheet.visibility:
                    yield sheet.name, (sheet.row_values(i) for i in range(sheet.nrows))
    else:
        raise ValueError("附件不是可识别的 Excel 文件")


def identity(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _rows(sheet, rows):
    columns = []
    employer = department = ""
    subheader = False
    for number, cells in enumerate(islice(rows, 50001), 1):
        if number > 50000 or len(cells) > 160:
            raise ValueError("职位表超出解析范围")
        values = [_text(c) for c in cells]
        if not any(values):
            continue
        labels = [c.replace(" ", "") for c in values]
        if "职位代码" in labels and ("招录机关（单位）" in labels or "招录机关" in labels):
            aliases = {
                "招录机关（单位）": "单位名称", "招录机关": "单位名称", "招录职位": "职位名称",
                "招录数量": "招录人数", "学历": "学历要求", "学位": "学位要求",
                "专业": "专业要求", "工作经历要求": "基层工作年限要求", "机构层级": "单位层级",
            }
            labels = [aliases.get(label, label) for label in labels]
        if "单位名称" in labels and {"岗位名称", "职位名称", "招聘岗位"}.intersection(labels):
            columns = labels
            employer = department = ""
            subheader = "报名条件" in columns and "岗位序列号" in columns
            continue
        if not columns:
            continue
        if subheader:
            if "专业要求" not in labels:
                raise ValueError(f"{sheet} 缺少报名条件子表头")
            columns = [b or a for a, b in zip(columns, labels)]
            subheader = False
            continue
        row = dict(zip(columns, values))
        if sum(bool(v) for v in values) == 1 and re.search("岗位信息表|合计|^说明", "".join(values)):
            continue
        # 石家庄岗位表按集团分块，每段重复两层表头；单位和子公司使用合并单元格。
        if "岗位序列号" in columns:
            if row.get("单位名称"):
                employer, department = row["单位名称"], ""
            field = "部门/子公司（分公司）"
            department = row.get(field) or department
            row["单位名称"], row[field] = employer, department
        yield number, row


def _position(source, sheet, number, row, region, scope):
    def value(*names):
        return next((row[k] for k in names if row.get(k)), None)

    employer = value("单位名称")
    title = value("职位名称", "招聘岗位", "岗位名称")
    count = value("招考人数", "招聘人数", "招录人数", "需求人数")
    code = value("职位代码", "岗位代码", "岗位序列号")
    if not employer or not title or not count or not count.isdecimal() or int(count) < 1:
        raise ValueError(f"{sheet} 第 {number} 行缺少单位、岗位或有效人数")
    if source in ("beijing_exam", "shijiazhuang_soe", "henan_exam_2026", "hubei_exam_2026") and not code:
        raise ValueError(f"{sheet} 第 {number} 行缺少岗位编号")
    department = value("用人部门", "部门/子公司（分公司）")
    key = code or identity(sheet, employer, row.get("考区", ""), title, department or "", row.get("序号", ""))
    extras = [scope] if scope else []
    for name in ("考区", "报考人员身份要求", "招聘范围", "性别要求", "职业资格证书等要求",
                 "是否要求相关职业资格", "最低服务年限要求", "其它条件", "其他条件", "其他招录条件及说明",
                 "体能测评项目和标准", "体检标准", "薪酬范围（元/月）", "其他要求", "招录对象",
                 "是否接受双学位", "是否进行体能测评", "是否组织专业科目考试", "备注"):
        if row.get(name):
            extras.append(f"{name}：{row[name]}")
    phones = [row[k] for k in ("考生咨询电话", "联系信息", "咨询电话1", "咨询电话2") if row.get(k)]
    # 考区不等同于工作城市，只用官方明确的招录地域。
    work = value("基层工作经历最低年限", "基层工作年限要求", "专业工作年限", "工作经验要求")
    majors = [f"{k}：{row[k]}" for k in ("研究生专业", "本科专业", "大专专业") if row.get(k)]
    if work and "应届毕业生" in work:
        extras.append(work)
        work = None
    return ParsedPosition(
        source_position_id=key, position_code=code, employer_name=employer, title=title,
        department=department, headcount=int(count), description=value("职位简介", "岗位职责"),
        education=value("学历要求", "最低学历要求"), degree=value("学位要求"),
        majors_raw=value("专业要求") or "\n".join(majors) or None, political_status=value("政治面貌"),
        work_experience=work,
        age_requirement=value("年龄要求", "最高年龄要求", "年龄"), household_requirement=value("户籍要求"),
        institution_nature=value("机构性质", "职位性质"), institution_level=value("职位层级", "单位层级"),
        exam_category=value("笔试考试科目"), position_attribute=value("岗位类别", "职位类别"),
        interview_ratio=value("面试人数与计划录用人数的比例", "计划聘用人数与面试人选的确定比例"),
        professional_test_required=value("是否组织专业能力测试", "是否组织专业考试"),
        contact_phone=" / ".join(phones) or None, other_requirements="\n".join(extras) or None,
        work_locations=[ParsedLocation(raw_text=value("工作地点") or region + "（招录范围）",
                                       precision=LocationPrecision.UNKNOWN, confidence=0.8)],
    )


def parse_book(source: str, data: bytes, region: str, label: str) -> list[ParsedPosition]:
    result = []
    for sheet, rows in _sheets(data):
        scope = label if source == "shijiazhuang_soe" else ""
        for number, row in _rows(sheet, rows):
            result.append(_position(source, sheet, number, row, region, scope))
    if not result:
        raise ValueError(f"未识别岗位表头或数据：{label[:100]}")
    return result


def parse_chengtong(text: str, employer: str) -> list[ParsedPosition]:
    section = re.search(r"[一二三四]、岗位职责与任职资格(.*?)[四五六]、招聘程序", text, re.S)
    if not section:
        raise ValueError("未识别中国诚通总部岗位章节")
    jobs = []
    parts = re.split(r"[（(][一二三四五六七八九十]+[）)]", section[1])[1:]
    for part in parts:
        match = re.fullmatch(r"\s*(.{1,100}?)\s*岗位职责[：:]\s*(.*?)\s*任职资格[：:]\s*(.+)", part, re.S)
        if not match:
            raise ValueError("无法区分总部岗位职责和资格")
        title, duties, requirements = (s.strip() for s in match.groups())
        education = re.search(r"(博士研究生|硕士研究生|大学本科|本科|博士|硕士)(?:及以上)?学历", requirements)
        major = re.search(r"学历[，,]([^；。\n]+专业)", requirements)
        jobs.append(ParsedPosition(
            source_position_id=identity(employer, title), title=title, employer_name=employer,
            description=duties, other_requirements=requirements,
            education=education[0] if education else None, majors_raw=major[1] if major else None,
        ))
    return jobs
