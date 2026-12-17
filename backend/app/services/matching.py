"""Single-user screening. Only simple, explicit conflicts rule a candidate out."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.db.models import CandidateProfile, Position as P, RecruitmentBatch as B
from app.domain.enums import RecruitmentStatus as Status
from app.services.positions import application_status_sql, build_position_query


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    education: Literal["大专", "本科", "硕士", "博士"] | None = None
    major: str | None = Field(None, min_length=1, max_length=80)
    age: int | None = Field(None, ge=16, le=80)
    graduation: int | None = Field(None, ge=1960, le=2100)
    politics: Literal["中共党员", "共青团员", "群众"] | None = None
    audience: Literal["graduate", "social"] | None = None
    experience: int | None = Field(None, ge=0, le=60)

    @model_validator(mode="after")
    def require_field(self):
        if all(v is None for v in self.model_dump().values()):
            raise ValueError("请至少填写一项报考条件")
        return self


def load_profile(session):
    record = session.get(CandidateProfile, 1)
    return Profile(**record.data) if record else None


LEVELS = ("大专", "本科", "硕士", "博士")
UNLIMITED = {"不限", "不限制", "无要求", "专业不限", "不限专业", "学历不限", "政治面貌不限", "年龄不限",
             "毕业年份不限", "无工作经验要求", "不要求", "无"}
MAJORS = {
    "计算机类": {"计算机科学与技术", "软件工程", "网络工程", "信息安全", "物联网工程", "数据科学与大数据技术"},
    "法学类": {"法学", "知识产权"},
    "经济学类": {"经济学", "经济统计学"},
    "工商管理类": {"会计学", "财务管理", "工商管理", "审计学", "市场营销"},
    "电子信息类": {"电子信息工程", "通信工程", "微电子科学与工程"},
}


def _education(value, text):
    text = text.replace("大学专科", "大专").replace("专科", "大专").replace("大学本科", "本科").replace("硕士研究生", "硕士").replace("博士研究生", "博士")
    m = re.fullmatch(r"(大专|本科|硕士|博士)(及以上|以上|及其以上|及以下|以下)?", text)
    if m:
        level, required = LEVELS.index(value), LEVELS.index(m[1])
        if not m[2]:
            return level == required
        return level >= required if "上" in m[2] else level <= required
    if text in {"研究生", "研究生及以上"}:
        return value in {"硕士", "博士"}
    choices = re.split("[、,/，或]", text)
    if all(t in LEVELS for t in choices):
        return value in choices


def _major(value, text):
    if re.search("不含|不招|除外|仅限|不包括|不得|方向|本科|研究生", text):
        return None
    options = [re.sub(r"^[A-Za-z]?\d{2,8}", "", t) for t in re.split(r"[、,，；; /或]", text)]
    if value in options:
        return True
    if any(value in MAJORS.get(t, ()) for t in options):
        return True
    disciplines = {"工学", "理学", "文学", "管理学", "经济学", "艺术学", "法学", "历史学", "医学", "教育学", "哲学", "农学"}
    if any(t in disciplines or t.endswith("类") or value in t or t in value for t in options):
        return None
    if all(re.fullmatch(r"[\u4e00-\u9fff]{2,18}", t) for t in options) and not re.search("详见|相关|参照|目录|附件|要求|不限|其他|等|专业", text):
        return False


def _age(value, text):
    if m := re.fullmatch(r"(\d+)周?岁?(?:至|到|[-~—～])(\d+)周?岁(?:以下|以内)?", text):
        return int(m[1]) <= value <= int(m[2])
    if m := re.fullmatch(r"(\d+)周?岁(?:及)?(以下|以内|以上)", text):
        return value >= int(m[1]) if m[2] == "以上" else value <= int(m[1])
    if m := re.fullmatch(r"(?:不超过|≤)(\d+)周?岁", text):
        return value <= int(m[1])


def _graduation(value, text):
    if m := re.fullmatch(r"(\d{4})(?:年|届)?(?:应届)?(?:毕业生)?", text):
        return value == int(m[1])
    if m := re.fullmatch(r"(\d{4})[年届]?(?:至|[-—~])(\d{4})[年届]?", text):
        return int(m[1]) <= value <= int(m[2])


def _experience(value, text):
    if m := re.fullmatch(r"(\d+|[一二两三四五六七八九十])年(?:及以上|以上)?(?:基层工作经历)?", text):
        return value >= (int(m[1]) if m[1].isdigit() else "〇一二三四五六七八九十".index(m[1].replace("两", "二")))


def _politics(value, text):
    options = re.split("[、,，/或]", text)
    if all(t in {"中共党员", "共青团员", "群众"} for t in options):
        return value in options


def evaluate(row, profile):
    """Return matched and uncertain dimensions. Missing data never counts as positive."""
    matched, review = [], []
    for label, value, raw, compare in (
        ("学历", profile.education, row.education, _education),
        ("专业", profile.major, row.majors_raw, _major),
        ("年龄", profile.age, row.age_requirement, _age),
        ("毕业年份", profile.graduation, row.graduate_year, _graduation),
        ("政治面貌", profile.politics, row.political_status, _politics),
        ("基层年限", profile.experience, row.work_experience, _experience),
    ):
        if value is None:
            continue
        text = re.sub(r"\s+", "", raw or "")
        if text in UNLIMITED and (text != "无" or label == "基层年限"):
            matched.append(label + "不限")
            continue
        result = compare(value, text) if text else None
        if result is False:
            return None
        (matched if result else review).append(label)
    if profile.audience:
        terms = row.other_requirements or ""
        fresh = row.audience_type == "FRESH_GRADUATE" or re.search(r"(仅限|限|须为|面向)(\d{4}届)?应届毕业生", terms)
        social = row.audience_type in {"SOCIAL", "EXPERIENCED"} or re.search(r"限社会人员|限非应届", terms)
        if bool(fresh) != bool(social) and not re.search("放宽|均可|不限|或", terms):
            if bool(fresh) != (profile.audience == "graduate"):
                return None
            matched.append("身份")
        else:
            review.append("身份")
    if not matched:
        return None
    return {"matched": matched, "review": review}


def candidates(filters, now):
    query = build_position_query(now=now, **filters).where(
        application_status_sql(now).in_([Status.OPEN, Status.UPCOMING])
    )
    return query.with_only_columns(
        P.id, P.created_at, P.education, P.majors_raw, P.age_requirement, P.graduate_year,
        P.political_status, P.work_experience, P.other_requirements, B.audience_type,
        B.application_start_at, B.application_end_at,
    )


def ranked_matches(session, profile, filters, now, strict=False):
    ranked = {}
    for row in session.execute(candidates(filters, now)):
        match = evaluate(row, profile)
        if match and (not strict or not match["review"]):
            ranked[row.id] = match
    return dict(sorted(ranked.items(), key=lambda pair: len(pair[1]["review"])))


def recommend(session, profile, filters, now, page, page_size, strict=False):
    ranked = ranked_matches(session, profile, filters, now, strict)
    ids = list(ranked)
    page_ids = ids[(page - 1) * page_size:page * page_size]
    jobs = {job.id: job for job in session.scalars(build_position_query().where(P.id.in_(page_ids)))}
    return [(jobs[i], ranked[i]) for i in page_ids if i in jobs], len(ids)
