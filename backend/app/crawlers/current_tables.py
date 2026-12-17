"""Structured vacancy tables from rolling official recruitment columns."""
import re
from io import BytesIO
from xml.etree.ElementTree import ParseError
from zipfile import ZipFile

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from app.crawlers.base import ParsedLocation, ParsedPosition
from app.crawlers.job_tables import _sheets, _text, identity
from app.crawlers.regional_tables import doctor_positions, school_rows
from app.domain.enums import LocationPrecision

TITLES = ("岗位名称", "招聘岗位", "岗位", "职位名称", "招聘岗位名称")
COUNTS = ("招聘人数", "人数", "招聘数量", "计划人数", "招收人数", "聘用人数")


def _word(data):
    with ZipFile(BytesIO(data)) as archive:
        info = archive.getinfo("word/document.xml")
        if len(archive.infolist()) > 2000 or info.file_size > 10 * 1024**2:
            raise ValueError("Word 岗位表解压后过大")
        try:
            return fromstring(archive.read(info), forbid_dtd=True)
        except (ParseError, DefusedXmlException) as exc:
            raise ValueError("无法解析 Word 岗位表") from exc


def _content(node):
    return "".join(t.text or "" for t in node.iterfind(".//{*}t")).strip()


def _word_tables(root):
    for table in root.findall(".//{*}tbl"):
        # Word's gridSpan merges horizontally. Keep columns aligned with the next header.
        def cells(row):
            result = []
            for cell in row.findall("{*}tc"):
                span = cell.find("{*}tcPr/{*}gridSpan")
                width = int(next(iter(span.attrib.values()), "1")) if span is not None else 1
                if not 1 <= width <= 160 or len(result) + width > 160:
                    raise ValueError("Word 岗位表列数异常")
                result.extend([_content(cell)] + [""] * (width - 1))
            return result

        yield "Word", (cells(row) for row in table.findall("{*}tr"))


def _rows(rows, employer, region):
    headers = []
    unit = previous_title = location = ""
    for index, values in enumerate(rows):
        if index > 50000:
            raise ValueError("岗位表行数超过限制")
        cells = [_text(x) for x in values]
        if not any(cells):
            continue
        labels = [re.sub(r"\s+", "", x).lstrip("*") for x in cells]
        if "招聘条件" in headers and ("专业要求" in labels or "专业" in labels):
            headers = [x or y for x, y in zip(labels, headers)]
            continue
        if set(labels).intersection(TITLES) or {"单位（岗位）名称", "岗位类别", "招聘人数"} <= set(labels):
            if "岗位名称" in labels and "招聘岗位" in headers and not set(headers).intersection(COUNTS):
                headers = [x or y for x, y in zip(labels, headers)]
            else:
                headers = labels
            unit = previous_title = location = ""
            continue
        if not headers:
            continue
        if ("资历要求" in headers and "学历" in labels) or ("条件要求" in headers and "专业要求" in labels):
            headers = [x or y for x, y in zip(labels, headers)]
            continue
        if "专业要求及代码" in headers and "研究生" in labels and "本科" in labels:
            headers = [x or y for x, y in zip(labels, headers)]
            continue
        fields = dict(zip(headers, cells))

        def get(*names):
            return next((fields[n] for n in names if fields.get(n)), "")

        count = re.fullmatch(r"(\d+)[名人]?", get(*COUNTS))
        if not count or not 0 < int(count[1]) <= 50000 or re.match(r"^(?:合计|总计|小计)", "".join(labels)):
            continue
        title = get(*TITLES)
        combined = get("单位（岗位）名称")
        if combined and "岗位类别" in headers:
            match = re.fullmatch(r"(.+?(?:医院|保健院|血站))\s*(.+)", combined)
            unit, title = match.groups() if match else (combined, get("岗位类别"))
        major = get("专业要求", "专业", "专业/方向", "专业和其他要求", "专业名称")
        if not major:
            major = next((v for k, v in fields.items() if k.startswith("专业要求（要求所学专业")), "")
        if not major:
            major = "\n".join(f"{n}：{fields[n]}" for n in (
                "研究生", "本科", "研究生专业要求", "本科专业要求", "大专专业要求",
                "专业要求(本科)", "专业要求(研究生)",
            ) if fields.get(n))
        if not title and major and ("专业/方向" in fields or (
            "学历要求（职称/证书）" in fields and not get("单位") and get("年龄要求")
        )):
            title = previous_title
        if not title or title in {"合计", "总计", "小计"}:
            continue
        previous_title = title
        unit = get("招聘单位", "用人单位", "企业全称", "公司", "单位名称", "事业单位", "学校名称", "单位") or unit
        location = get("工作地点") or location
        code = get("岗位代码", "岗位编号", "编号", "单位（岗位）代码", "序号", "序号(岗位代码)")
        department = get("部门", "招聘部门", "用人部门")
        requirements = "；".join(filter(None, [
            get("其他资格条件", "其他条件", "其他要求"), get("岗位要求", "招聘要求", "岗位任职要求", "任职要求"),
            get("学历及专业要求"), get("招聘对象"), get("备注", "其它说明"),
            get("其他条件要求", "其它条件要求", "任职条件"),
            get("资格条件", "相关条件"), get("其他说明"), get("性别"), get("考生类别"),
        ]))
        yield ParsedPosition(
            source_position_id=identity(unit or employer, code, department, title,
                                        major if "专业/方向" in fields else
                                        get("年龄要求") if "学历要求（职称/证书）" in fields else ""),
            position_code=code or None, title=title, employer_name=unit or employer,
            department=department or None, headcount=int(count[1]),
            description=get("岗位描述", "岗位职责", "主要岗位职责", "岗位简介", "岗位任务", "岗位说明") or None,
            education=get("学历要求", "学历", "学历要求（职称/证书）", "学历学位", "学历学位要求") or None,
            degree=get("学位要求", "学位") or None,
            majors_raw=major or None, work_experience=get("经验要求", "工作经验") or None,
            political_status=get("政治面貌") or None, age_requirement=get("年龄", "年龄上限", "年龄要求") or None,
            other_requirements=requirements or None,
            work_locations=[ParsedLocation(raw_text=location or (f"{region}（招录范围）" if region else "未注明"),
                                           precision=LocationPrecision.UNKNOWN, confidence=0.8)],
        )


def _employer(title):
    title = re.sub(r"^20\d{2}年度?", "", title)
    prefix = re.split(r"20\d{2}年|(?:公开|社会|岗位|校园)?招聘", title, maxsplit=1)[0]
    name = re.match(r"[^（]+(?:公司|集团|学院|大学|学校|中心|博物馆|医院)(?:（[^）]+）)?", prefix)
    return name[0] if name else prefix


def parse_current_book(key, data, title, region, is_word):
    employer = _employer(title)
    if key in {"yancheng_doctors", "yancheng_companies"}:
        return list(doctor_positions(key, data, region))
    if key == "minhou_teachers":
        employer = "闽侯县教育局"
    if key == "changshu_education":
        employer = employer.removeprefix("常熟市教育局下属事业单位")
    if is_word:
        root = _word(data)
        if key == "cscec_development":
            paragraphs = [p for node in root.findall("./{*}body/{*}p") if (p := _content(node))]
            if paragraphs and paragraphs[0].endswith("岗") and "岗位职责" in "".join(paragraphs[1:3]):
                return [ParsedPosition(source_position_id=identity(employer, paragraphs[0]),
                                       employer_name=employer, title=paragraphs[0],
                                       description="\n".join(paragraphs[1:]))]
        sheets = _word_tables(root)
    elif key in {"minhou_teachers", "sheyang_teachers"}:
        sheets = [("教师岗位", school_rows(data))]
    else:
        sheets = _sheets(data)
    positions = [p for _, rows in sheets for p in _rows(rows, employer, region)]
    if not positions:
        raise ValueError("未识别岗位名称和招聘人数列")
    if key == "dongguan_teachers":
        for position in positions:
            position.other_requirements = "；".join(filter(None, [
                position.other_requirements, "报考专业请核对公告附件中的教师岗位专业对照表。",
            ]))
    return positions


def parse_enterprise_text(text, title, key):
    text = re.sub(r"\s+", "", text)
    if key == "sichuan_soe":
        section = re.search(
            r"岗位名称：([^。]{2,150})。（二）招聘人数：每个岗位(\d+)人，合计(\d+)人。"
            r"（三）工作地点：([^。]{2,90})。", text,
        )
        if not section:
            raise ValueError("未提取到明确岗位和人数，图片岗位表请查原公告")
        names = section[1].split("、")
        if len(names) * int(section[2]) != int(section[3]):
            raise ValueError("公告岗位人数合计不一致")
        rows = [(name, int(section[2])) for name in names]
        location = section[4]
        employer = _employer(title)
    else:
        rows = [(name, int(count)) for name, count in re.findall(
            r"[一二三四五六七八九十]+、(?:招聘岗位)?([^，。：（）]{2,50}岗)（(\d+)人）(?=（一）岗位职责|二、岗位职责)", text
        )]
        place = re.search(r"工作地点：([^。]{1,65})。", text)
        location = place[1] if place else "未注明"
        employer = "中国建筑第二工程局有限公司"
    return [ParsedPosition(
        source_position_id=identity(employer, name), title=name, employer_name=employer, headcount=count,
        other_requirements="任职资格及投递要求请查阅招聘公告原文。",
        work_locations=[ParsedLocation(raw_text=location, precision=LocationPrecision.UNKNOWN, confidence=0.9)],
    ) for name, count in rows]


def parse_shanghai_text(text, title):
    """Only parse bounded vacancy sections, never general staffing figures."""
    text = re.sub(r"\s+", "", text)
    employer = _employer(title)
    if not employer:
        return []
    section = re.search(r"一、招聘(?:岗位及职数|单位、岗位及人数)(.{1,400}?)二、", text)
    if section:
        body = re.sub(r"^本次招聘岗位：|，均属事业编制。?$", "", section[1])
    else:
        single = re.search(r"面向社会公开招聘([^，。；\d]{2,24}\d+[名人])。三、招聘要求", text)
        if not single:
            return []
        body = single[1]
    jobs = []
    while body:
        match = re.match(r"([^，。、：；\d]{2,40})(?:，事业编制，|，职数|，)?(\d+(?:-\d+)?)[名人][；。]?", body)
        if not match:
            return []
        name, count = match.groups()
        jobs.append(ParsedPosition(
            source_position_id=identity(employer, name), title=name, employer_name=employer,
            headcount=int(count) if count.isdecimal() else None,
            other_requirements=f"计划招聘{count}人，岗位条件请查看公告原文。",
            work_locations=[ParsedLocation(raw_text="上海市", precision=LocationPrecision.PROVINCE, confidence=0.8)],
        ))
        body = body[match.end():]
    return jobs
