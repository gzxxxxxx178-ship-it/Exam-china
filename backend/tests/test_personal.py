from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from app.db.models import JobAlert, Organization, Position, RecruitmentBatch, SourceRegistry
from app.domain.enums import RecruitmentStatus as Status, RecruitmentType
from app.services.alerts import sync_alerts
from app.services.matching import Profile, evaluate


@pytest.fixture
def active(session, settings):
    now = datetime.now(UTC)
    batch = RecruitmentBatch(
        source_id=session.scalar(select(SourceRegistry.id).filter_by(key="zju_soe")),
        organization=Organization(canonical_name="电力公司", organization_type="SOE_CENTRAL"),
        source_batch_id="current", status=Status.OPEN, year=now.year, title="公开招聘",
        recruitment_type=RecruitmentType.SOE_CENTRAL, content_hash="x"*64,
        source_url="https://example.org/jobs", first_seen_at=now, last_seen_at=now,
        application_start_at=now - timedelta(days=1), application_end_at=now + timedelta(hours=12),
    )
    batch.positions.extend([
        Position(title="开发岗", education="本科及以上", majors_raw="计算机类、数学", graduate_year="2027届",
                 age_requirement="18至35周岁", work_experience="不限", political_status="不限",
                 other_requirements="限应届毕业生", is_favorite=True),
        Position(title="研究岗", education="硕士及以上", majors_raw="软件工程", age_requirement="25岁以下"),
        Position(title="待核岗", education="本科", majors_raw=None),
    ])
    session.add(batch)
    session.commit()
    return batch


FULL = dict(education="本科", major="软件工程", age=25, graduation=2027,
            audience="graduate", experience=0, politics="群众")


def test_profile_and_ranked_export(client, active):
    assert client.get("/api/profile").json() is None
    assert client.get("/api/recommendations").status_code == 409
    for invalid in [{}, {"age": 11}, {"major": " "}, {"education": "大二"}, {"other": 2}]:
        assert client.put("/api/profile", json=invalid).status_code == 422
    assert client.put("/api/profile", json=FULL).json() == FULL
    assert client.get("/api/profile").json() == FULL
    result = client.get("/api/recommendations?page_size=1").json()
    assert result["total"] == 2
    assert result["items"][0]["title"] == "开发岗"
    assert result["items"][0]["match"]["review"] == []
    other = client.get("/api/recommendations?page_size=1&page=2").json()["items"][0]
    assert "专业" in other["match"]["review"]
    assert client.get("/api/recommendations?categories=SOE_LOCAL").json()["total"] == 0
    assert client.get("/api/recommendations?favorites_only=true").json()["total"] == 1
    assert client.get("/api/recommendations?strict=true").json()["total"] == 1
    result = client.get("/api/recommendations/export?strict=true")
    sheet = load_workbook(BytesIO(result.content)).active
    assert sheet.max_row == 2 and sheet.cell(2, 2).value == "开发岗"
    assert client.delete("/api/profile").status_code == 200
    assert client.get("/api/profile").json() is None
    assert client.get("/api/positions/summary").json()["favorites"] == 1


@pytest.mark.parametrize("change", [
    {"age": 36}, {"graduation": 2026}, {"audience": "social"}, {"education": "大专"},
])
def test_conflicts(active, change):
    row = active.positions[0]
    row.audience_type = None
    assert evaluate(row, Profile(**(FULL | change))) is None


def test_ambiguous_limits_and_age_boundary(active):
    row = active.positions[0]
    row.political_status = "中共党员"
    row.work_experience = "两年及以上"
    assert evaluate(row, Profile(politics="群众")) is None
    assert evaluate(row, Profile(experience=1)) is None
    assert evaluate(row, Profile(age=35, experience=2))["review"] == []
    row.age_requirement = "35周岁以下，博士放宽至40周岁"
    assert evaluate(row, Profile(age=38, education="博士"))["review"] == ["年龄"]
    assert evaluate(row, Profile(age=38)) is None
    row.majors_raw = "会计学"
    assert evaluate(row, Profile(major="软件工程", education="本科")) is None


RULE = dict(name="开发", filters={"keyword":"开发", "categories":["SOE_CENTRAL"]},
            kinds=["new", "start", "end"], hours=24)


def test_new_vs_existing_read_pause_and_expiry(client, active, session):
    sub = client.post("/api/subscriptions", json=RULE).json()["id"]
    path = f"/api/subscriptions/{sub}"
    assert client.post("/api/subscriptions", json=RULE).status_code == 409
    assert client.get("/api/subscriptions").json()[0]["enabled"]
    alerts = client.get("/api/alerts").json()
    assert alerts["unread"] == 1 and alerts["items"][0]["kind"] == "end"
    client.put("/api/alerts/read", json={"id":alerts["items"][0]["id"]})
    session.add_all([Position(batch_id=active.id, title="开发新岗"), Position(batch_id=active.id, title="服务岗")])
    session.commit()
    for _ in range(2):
        assert client.post("/api/alerts/check").status_code == 200
    alerts = client.get("/api/alerts?unread_only=true").json()
    assert alerts["unread"] == 2
    assert {a["kind"] for a in alerts["items"]} == {"end", "new"}
    assert all(a["title"] == "开发新岗" for a in alerts["items"])
    assert client.put(path, json={"enabled":False}).status_code == 200
    assert not client.get("/api/alerts").json()["items"]
    client.put(path, json={"enabled":True})
    assert client.get("/api/alerts").json()["unread"] == 2
    client.put("/api/alerts/read", json={"all":True})
    assert client.get("/api/alerts").json()["unread"] == 0
    sync_alerts(session, active.application_end_at + timedelta(seconds=1))
    assert not client.get("/api/alerts").json()["items"]
    assert client.delete(path).status_code == 200
    assert client.get("/api/subscriptions").json() == []


def test_start_deadline_change_and_cancel(client, active, session):
    now = datetime.now(UTC)
    active.application_start_at = now + timedelta(hours=23)
    active.application_end_at = now + timedelta(days=2)
    session.commit()
    client.post("/api/subscriptions", json=RULE)
    assert client.get("/api/alerts").json()["items"][0]["kind"] == "start"
    sync_alerts(session, now + timedelta(hours=24))
    alerts = client.get("/api/alerts").json()
    assert len(alerts["items"]) == 1 and alerts["items"][0]["kind"] == "end"
    client.put("/api/alerts/read", json={"all":True})
    active.application_end_at -= timedelta(hours=1)
    session.commit()
    sync_alerts(session, now + timedelta(hours=24))
    assert client.get("/api/alerts").json()["unread"] == 1
    active.status = Status.CANCELLED
    session.commit()
    sync_alerts(session, now + timedelta(hours=24))
    assert not client.get("/api/alerts").json()["items"]


def test_subscription_follows_profile_and_delete_cascades(client, active, session):
    rule = RULE | {"mode":"strict", "filters":{}}
    assert client.post("/api/subscriptions", json=rule).status_code == 409
    client.put("/api/profile", json=FULL)
    sub = client.post("/api/subscriptions", json=rule).json()["id"]
    assert client.get("/api/alerts").json()["unread"] == 1
    client.put("/api/profile", json={"education":"本科"})
    assert client.get("/api/alerts").json()["unread"] == 2
    client.delete("/api/profile")
    assert client.get("/api/alerts").json()["unread"] == 0
    client.put("/api/profile", json=FULL)
    assert client.delete(f"/api/subscriptions/{sub}").status_code == 200
    assert session.scalar(select(JobAlert)) is None


@pytest.mark.parametrize("change", [{"hours":0}, {"hours":169}, {"kinds":[]}, {"name":" "},
                                    {"filters":{"statuses":["CLOSED"]}}])
def test_bad_subscriptions(client, change):
    assert client.post("/api/subscriptions", json=RULE | change).status_code == 422
