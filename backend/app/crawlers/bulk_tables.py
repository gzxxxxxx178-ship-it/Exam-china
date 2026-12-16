"""Official joint recruitment workbooks. Recognize layouts by their actual headings."""
import re

from app.crawlers.base import ParsedLocation, ParsedPosition
from app.crawlers.job_tables import _sheets, _text, identity
from app.domain.enums import LocationPrecision
from app.importers.national_exam_positions import MUNICIPALITIES, PROVINCE_CODES


# Required headings, optional subheader(s) separated by "/", columns merged across rows.
SICHUAN = ("市州 招聘单位 招聘岗位情况", "岗位名称 岗位编码 招聘名额（人）", "")
LAYOUTS = {
    "zibo_health_2026": ("招聘单位 招聘岗位 招聘计划 最低学历要求", "", "招聘单位"),
    "sheyang_health_2027": ("序号 单位名称 岗位名称 人数", "", ""),
    "guangan_institution_2026": SICHUAN,
    "aba_institution_2026": SICHUAN,
    "hanzhong_institution_2026": ("单位名称 岗位代码 岗位简称", "招聘计划 学历层次/大专 本科 研究生", ""),
    "ganyu_soe_2026": ("招聘单位 招聘岗位 招聘人数", "单位名称 岗位名称 岗位代码", ""),
    "huairou_soe_2027": ("序号 单位名称 招聘职位 招聘人数", "", "单位名称 联系电话"),
    "nanjing_institution_2026": ("招聘单位 招聘岗位 政策咨询电话", "高中语文 高中数学", ""),
    "zengcheng_institution_2027": ("招聘单位 拟招人数 岗位职责 岗位等级", "", ""),
    "guangdong_institution_2026": ("岗位代码 岗位职责任务 聘用人数 招聘单位", "", ""),
    "hubei_institution_2026": ("招聘单位名称 岗位代码 岗位名称 招聘计划人数", "", ""),
    "ezhou_institution_2026": ("招聘单位 岗位名称 岗位代码 招聘人数", "", ""),
    "jiangsu_institution": ("招聘单位 招聘岗位 拟招聘人数", "名称 单位代码 岗位代码 岗位名称", "名称 单位代码"),
    "luoyang_institution_2026": ("招聘单位 岗位类别及等级 岗位代码 招聘人数", "", ""),
    "pingdingshan_institution_2026": ("招聘单位 岗位类别及等级 岗位代码 招聘人数", "", ""),
    "jilin_soe": ("序号 招聘单位 岗位名称 岗位要求 招聘人数", "专业 学历 其他要求", ""),
    "suzhou_soe": ("序号 单位名称 紧缺岗位 需求人数", "", ""),
    "yancheng_soe_2026": ("主管部门（企业）名称 单位（岗位）名称 单位（岗位）代码 招聘人数", "", "主管部门（企业）名称"),
    "yancheng_transport_2026": ("用人企业名称 拟招聘部门及岗位 招聘人数", "", "用人企业名称"),
    "funing_soe_2026": ("招聘单位 招聘岗位 招聘人数", "岗位名称 职位代码 学历", "招聘单位 岗位名称"),
    "huaian_soe": ("招聘单位 招聘岗位 招聘人数", "年龄 专业要求 任职要求", "招聘单位"),
    "aba_soe_2026": ("招聘单位 岗位名称 考核招聘名额", "", ""),
    "tibet_central_2026": ("所属集团 所属企业 职位名称 招聘人数 中智招聘网-职位链接", "", ""),
}
PROVINCES = {
    re.sub(r"维吾尔自治区|壮族自治区|回族自治区|自治区|省|市", "", name): name
    for name in PROVINCE_CODES if PROVINCE_CODES[name] < "710000"
}
PREFECTURES = {
    "凉山": "凉山彝族自治州", "甘南": "甘南藏族自治州", "甘孜": "甘孜藏族自治州",
    "阿坝": "阿坝藏族羌族自治州",
}


def _city(value):
    parts = value.split("|")
    province = PROVINCES.get(parts[0])
    if not province:
        return value or "未注明"
    if len(parts) == 1:
        return province
    city = parts[1]
    if province in MUNICIPALITIES:
        city = ""
    elif city and not city.endswith(("市", "盟", "自治州", "地区", "新区")):
        city = PREFECTURES.get(city, city + "市")
    return province + city + "".join(parts[2:])


def _records(key, sheet, rows, label):
    header, subheader, merged = LAYOUTS[key]
    if key == "zengcheng_institution_2027" and "B类" in label:
        subheader = "本科 研究生"
    levels = [header, *filter(None, subheader.split("/"))]
    columns = []
    carry = {}
    for number, cells in enumerate(rows, 1):
        # Some sheets have styled empty rows to the Excel row limit.
        if not any(value is not None and value != "" for value in cells):
            continue
        values = [_text(value) for value in cells]
        if not any(values):
            continue
        if number > 50000 or len(values) > 160:
            raise ValueError(f"{sheet} 超出解析范围")
        if levels:
            labels = [v.replace(" ", "") for v in values]
            if not set(levels[0].split()).issubset(labels):
                if not columns:
                    continue
                raise ValueError(f"{sheet} 缺少预期的子表头")
            levels.pop(0)
            columns = [sub or top for top, sub in zip(columns, labels, strict=True)] if columns else labels
            continue
        first = next(v for v in values if v)
        if re.match(r"^(合计|总计|小计|注[:：]|备注[:：]|说明[:：])", first):
            continue
        row = {field: val for field, val in zip(columns, values) if field}
        if key == "huairou_soe_2027" and not any(values[1:]):
            continue  # A merged two-person vacancy has two serial numbers.
        if key == "nanjing_institution_2026":
            for subject, count in row.items():
                if subject.startswith("高中") and count and count != "0":
                    yield number, {**row, "岗位名称": subject + "教师", "招聘人数": count}
            continue
        for field in merged.split():
            if row.get(field):
                carry[field] = row[field]
            else:
                row[field] = carry.get(field, "")
        yield number, row
    if levels and columns:
        raise ValueError(f"{sheet} 缺少子表头")


def _position(key, sheet, number, row, region, label):
    def value(*names):
        return next((row[k] for k in names if row.get(k)), None)

    employer = value("招聘单位名称", "招聘单位", "单位名称", "名称", "主管部门（企业）名称", "所属企业", "用人企业名称")
    title = value("岗位名称", "职位名称", "招聘职位", "岗位简称", "紧缺岗位", "单位（岗位）名称",
                  "拟招聘部门及岗位", "招聘岗位", "岗位职责任务", "岗位类别及等级", "岗位职责")
    count = value("聘用人数", "招聘人数", "招聘计划人数", "需求人数", "拟招聘人数", "考核招聘名额",
                  "拟招人数", "招聘计划", "招聘名额（人）", "人数")
    codes = ("岗位代码", "职位代码", "单位（岗位）代码", "岗位编码")
    code = value(*codes)
    if not employer or not title or not count or not count.isdecimal() or not 0 < int(count) < 1000000:
        raise ValueError(f"{sheet} 第 {number} 行缺少单位、职位或有效人数")
    if any(k in row for k in codes) and not code:
        raise ValueError(f"{sheet} 第 {number} 行缺少岗位代码")
    address = value("工作地点") or (region + "（招录范围）" if region else "未注明")
    extra = []
    if key == "tibet_central_2026":
        extra.append("西藏籍高校毕业生专项，生源等资格条件和岗位有效期请查原公告及企业招聘页。")
        address = _city(row.get("工作城市（取到三级地区：省-市-区）", ""))
        link = row["中智招聘网-职位链接"]
        if not re.fullmatch(r"https://www\.ciiczhaopin\.com/position/detail\?uuid=[\da-fA-F]{32}", link):
            raise ValueError(f"{sheet} 第 {number} 行无有效职位链接")
        uid = identity(link)
    elif key == "jilin_soe":
        extra.append(sheet)
        if address.startswith(("长春市", "延吉市", "通化市", "白山市", "延边朝鲜族", "吉林市", "白城市", "梅河口市", "伊通县", "延边州")):
            address = "吉林省" + address
        elif address.startswith("青岛市"):
            address = "山东省" + address
        uid = identity(sheet, row["序号"], employer, title)
    elif key == "zengcheng_institution_2027":
        extra.append(label)
        uid = identity(label, row["序号"], employer)
    elif key == "nanjing_institution_2026":
        extra.append("专业范围请核对公告附件中的学科对应专业目录。")
        uid = identity(employer, title)
    elif key == "suzhou_soe":
        extra.append("紧缺人才需求目录，请向企业核实当前招聘安排。")
        uid = identity(employer, title, row["序号"])
    elif code:
        uid = identity(value("单位代码", "主管部门（企业）代码") or "", code)
    else:
        uid = identity(sheet, employer, title, value("序号") or "")

    for field, text in row.items():
        if text and (field in {
            "考区", "考生类别", "岗位等级", "职称等级", "职称系列", "其他要求", "其他条件", "备注",
            "招聘对象", "招聘高校范围", "准入类专业技术职业资格", "准入类技能人员职业资格", "职业技能等级要求",
            "专项招聘对象", "退役军人年龄放宽", "残疾人岗位其他条件", "考试方式", "其他说明",
            "薪资待遇及其他待遇", "岗位年薪", "税前年薪（元）", "任职能力要求", "任职要求", "招聘条件",
            "所属集团", "职位性质", "薪资范围", "薪资类型", "学历类别", "中智招聘网-职位链接",
            "岗位要求", "薪资", "福利待遇", "笔试科目", "职称/资格证书", "最低服务期", "其他资格条件",
            "招聘报名邮箱", "其他条件要求",
            "考试形式和所占比例", "招聘范围", "说明", "县市区", "区域",
        } or field.startswith("（放宽年龄）")):
            extra.append(f"{field}：{text}")
    majors = [f"{k}：{v}" for k, v in row.items()
              if v and (k.startswith(("专业要求(", "岗位所需")) or k in (
                  "大专", "本科", "研究生", "研究生专业要求", "本科专业要求"
              ))]
    return ParsedPosition(
        source_position_id=uid, position_code=code, employer_name=employer, title=title,
        department=value("用人部门", "工作部门"), description=value("岗位描述", "岗位职责任务", "岗位职责", "岗位说明"),
        headcount=int(count), education=value("学历要求", "学历", "学历学位", "学历/学位", "学历层次", "最低学历要求"),
        degree=value("学位要求", "学位", "最低学位要求"),
        majors_raw="\n".join(majors) or value("专业要求", "专业", "专业（学科）及专业代码", "专业（学科）"),
        political_status=value("政治面貌"), work_experience=value("工作经历", "专业工作经历", "工作经历要求"),
        age_requirement=value("年龄"), exam_category=value("考试类别小类", "所属小类", "考试类别", "笔试类别"),
        institution_nature=value("经费来源", "经费供给形式", "单位性质", "公益类别/经费形式"),
        interview_ratio=value("面试入围比例"),
        position_attribute=value("岗位类别", "职位类别", "岗位类别及等级"),
        contact_phone=value("用人单位联系人及联系方式", "咨询电话（区号0512）", "招聘单位联系电话",
                            "政策咨询电话、传真、联系人", "政策咨询电话", "联系电话", "咨询电话",
                            "岗位咨询联系人及电话", "招聘部门（单位）联系人及政策咨询电话"),
        other_requirements="\n".join(extra) or None,
        work_locations=[ParsedLocation(raw_text=address, precision=LocationPrecision.UNKNOWN, confidence=0.8)],
    )


def parse_bulk_book(key: str, data: bytes, region: str, label: str) -> list[ParsedPosition]:
    results = []
    for sheet, rows in _sheets(data):
        for number, row in _records(key, sheet, rows, label):
            results.append(_position(key, sheet, number, row, region, label))
    if not results:
        raise ValueError("未识别联合招聘岗位表或数据")
    return results
