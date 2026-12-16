import hashlib

import pytest
from sqlalchemy import select

from app.db.models import Position, RawDocument, RecruitmentBatch
from app.importers.state_grid_pdf import (
    StateGridPdfDocument,
    StateGridPdfRow,
    import_state_grid_pdf,
    parse_table,
)


def test_parse_table_inherits_merged_city_cells() -> None:
    rows = parse_table(
        [
            ["所在地", "单位名称", "招聘专业类别", "学历要求"],
            ["南昌市", "南昌南供电力设计院有限公司", "电工类", "硕士研究生及以上"],
            [None, "南昌通源实业有限公司", "财务会计类", "硕士研究生及以上"],
        ]
    )
    assert [row.city_name for row in rows] == ["南昌市", "南昌市"]
    assert rows[1].employer_name == "南昌通源实业有限公司"


def test_parse_table_rejects_unknown_headers() -> None:
    with pytest.raises(ValueError, match="预期的招聘需求表头"):
        parse_table([["城市", "单位", "专业", "学历"]])


def test_multiple_roles_and_legacy_reimport(tmp_path, settings, session, monkeypatch):
    path = tmp_path / "需求.pdf"
    path.write_bytes(b"sample")
    original = StateGridPdfRow("南昌市", "同一单位", "电工类", "本科")
    rows = [original]
    document = StateGridPdfDocument("2027年招聘", 2027, rows)
    monkeypatch.setattr("app.importers.state_grid_pdf.parse_state_grid_pdf", lambda _: document)
    import_state_grid_pdf(session, settings, path)
    old = session.scalars(select(Position)).one()
    batch = old.batch
    old_id = old.id
    legacy = "kechen-2027-" + hashlib.sha256("同一单位".encode()).hexdigest()[:16]
    old.source_position_id = legacy
    session.commit()
    rows.extend([
        StateGridPdfRow("南昌市", "同一单位", "财务类", "本科"),
        StateGridPdfRow("南昌市", "同一单位", "电工类", "硕士"),
        StateGridPdfRow("九江市", "同一单位", "电工类", "本科"),
        original,
    ])
    preview = import_state_grid_pdf(session, settings, path, dry_run=True)
    assert preview["positions"] == 4 and preview["duplicate_rows"] == 1
    assert session.scalars(select(Position)).one().source_position_id == legacy
    result = import_state_grid_pdf(session, settings, path)
    assert result["inserted"] == preview["inserted"] == 3
    assert result["updated"] == preview["updated"] == 1
    assert session.get(Position, old_id).source_position_id == original.position_id(2027)
    rows.reverse()
    again = import_state_grid_pdf(session, settings, path)
    assert again["unchanged"] == 4 and again["inserted"] == 0
    assert len(session.scalars(select(Position)).all()) == 4
    assert len(batch.positions) == 4
    assert len(session.scalars(select(RecruitmentBatch)).all()) == 1
    assert len(session.scalars(select(RawDocument)).all()) == 1
