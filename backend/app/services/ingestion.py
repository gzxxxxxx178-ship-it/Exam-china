import asyncio
import hashlib
import re
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.config import Settings
from app.crawlers.base import DiscoveredItem, ParsedRecruitment, RawPayload, SourceAccessBlockedError
from app.crawlers.campus_soe import CAMPUS, CampusJobs
from app.crawlers.registry import create_adapter
from app.crawlers.directory import DIRECTORIES, DirectoryJobs
from app.crawlers.official_jobs import BEIJING, FEEDS, OfficialJobs, OutsideWindow, UnsupportedNotice
from app.db.models import (
    CrawlRun,
    ExamEvent,
    Organization,
    Position,
    RawDocument,
    RecruitmentBatch,
    Revision,
    SourceRegistry,
)
from app.domain.enums import CrawlStatus, RecruitmentStatus, SourceHealth
from app.domain.status import APPLICATION_STATES, effective_status
from app.importers.national_exam_positions import sync_positions


STATUS_RANK = {
    RecruitmentStatus.UNKNOWN: -1,
    RecruitmentStatus.UPCOMING: 0,
    RecruitmentStatus.OPEN: 1,
    RecruitmentStatus.CLOSED: 2,
    RecruitmentStatus.EXAM: 3,
    RecruitmentStatus.INTERVIEW: 4,
    RecruitmentStatus.RESULT: 5,
    RecruitmentStatus.FINISHED: 6,
    RecruitmentStatus.CANCELLED: 7,
}


def _save_raw(settings: Settings, source_key: str, payload: RawPayload) -> tuple[Path, str]:
    digest = hashlib.sha256(payload.body).hexdigest()
    directory = settings.raw_data_path / source_key / str(payload.fetched_at.year)
    directory.mkdir(parents=True, exist_ok=True)
    safe_item_id = re.sub(r"[^A-Za-z0-9._-]", "_", payload.source_item_id)[:120]
    if not safe_item_id:
        safe_item_id = digest[:16]
    target = directory / f"{safe_item_id}-{digest[:12]}.json"
    if not target.exists():
        temporary = target.with_suffix(".tmp")
        temporary.write_bytes(payload.body)
        temporary.replace(target)
    return target, digest


def _upsert_recruitment(
    session: Session,
    source: SourceRegistry,
    parsed: ParsedRecruitment,
    raw_document: RawDocument,
    content_hash: str,
    *,
    reparse: bool = False,
) -> tuple[bool, bool]:
    organization = session.scalar(
        select(Organization).where(
            Organization.canonical_name == parsed.organization_name
        )
    )
    if organization is None:
        organization = Organization(
            canonical_name=parsed.organization_name,
            organization_type=parsed.organization_type,
            official_url=(
                str(parsed.organization_official_url)
                if parsed.organization_official_url
                else None
            ),
        )
        session.add(organization)
        session.flush()

    query = select(RecruitmentBatch).where(
        RecruitmentBatch.source_id == source.id,
        RecruitmentBatch.source_batch_id == parsed.source_batch_id,
    )
    if parsed.positions:
        query = query.options(selectinload(RecruitmentBatch.positions).selectinload(Position.locations))
    batch = session.scalar(query)
    now = datetime.now(UTC)
    created = batch is None
    changed = False
    if batch is None:
        batch = RecruitmentBatch(
            source_batch_id=parsed.source_batch_id,
            organization_id=organization.id,
            source_id=source.id,
            title=parsed.title,
            recruitment_type=parsed.recruitment_type,
            audience_type=parsed.audience_type,
            year=parsed.year,
            batch_no=parsed.batch_no,
            publish_at=parsed.publish_at,
            application_start_at=parsed.application_start_at,
            application_end_at=parsed.application_end_at,
            status=parsed.status,
            source_url=str(parsed.source_url),
            first_seen_at=now,
            last_seen_at=now,
            content_hash=content_hash,
        )
        session.add(batch)
        session.flush()
    else:
        batch.last_seen_at = now
        if source.key in CAMPUS and batch.audience_type != parsed.audience_type:
            batch.audience_type = parsed.audience_type
            changed = True
        if parsed.publish_at is not None and (
            batch.publish_at is None or parsed.publish_at < batch.publish_at
        ):
            batch.publish_at = parsed.publish_at
            changed = True
        for field in ("application_start_at", "application_end_at"):
            value = getattr(parsed, field)
            if value is not None and getattr(batch, field) != value:
                setattr(batch, field, value)
                changed = True
        status = max((batch.status, parsed.status), key=STATUS_RANK.__getitem__)
        if reparse and status in APPLICATION_STATES and batch.application_end_at is None:
            # 旧版解析器可能在没有报名时间的情况下误报已截止。
            status = parsed.status
        status = effective_status(status, batch.application_start_at, batch.application_end_at, now)
        if batch.status != status:
            batch.status = status
            changed = True

    if parsed.positions:
        rows = (
            (p.model_dump(exclude={"work_locations"}),
             p.work_locations[0].raw_text if p.work_locations else "未注明")
            for p in parsed.positions
        )
        counts = sync_positions(session, batch, rows, dry_run=False)
        if not created and (counts["inserted"] or counts["updated"]):
            changed = True
        batch.content_hash = content_hash
        batch.title = parsed.title
        batch.source_url = str(parsed.source_url)

    for parsed_event in parsed.events:
        event = session.scalar(
            select(ExamEvent).where(
                ExamEvent.batch_id == batch.id,
                ExamEvent.source_event_id == parsed_event.source_event_id,
            )
        )
        values = {
            "event_type": parsed_event.event_type,
            "status": "PUBLISHED" if parsed_event.source_event_id == parsed.source_item_id else "SCHEDULED",
            "title": parsed_event.title,
            "start_at": parsed_event.start_at,
            "end_at": parsed_event.end_at,
            "province_code": parsed_event.province_code,
            "city_code": parsed_event.city_code,
            "source_url": str(parsed_event.source_url),
        }
        if event is None:
            session.add(
                ExamEvent(
                    batch_id=batch.id,
                    source_event_id=parsed_event.source_event_id,
                    **values,
                )
            )
            changed = changed or not created
        else:
            for field, value in values.items():
                if getattr(event, field) != value:
                    setattr(event, field, value)
                    changed = True

    # 相同原文用新版解析器回填字段，不应生成公告修订记录。
    if reparse:
        return created, changed
    previous = session.scalar(
        select(RawDocument)
        .where(
            RawDocument.source_id == source.id,
            RawDocument.canonical_url == raw_document.canonical_url,
            RawDocument.id != raw_document.id,
        )
        .order_by(RawDocument.fetched_at.desc())
    )
    if previous is not None and previous.content_hash != content_hash:
        revision_no = (
            session.scalar(
                select(func.max(Revision.revision_no)).where(Revision.batch_id == batch.id)
            )
            or 0
        ) + 1
        session.add(
            Revision(
                batch_id=batch.id,
                raw_document_id=raw_document.id,
                revision_no=revision_no,
                content_hash=content_hash,
                changed_fields={"source_url": raw_document.canonical_url},
                detected_at=now,
            )
        )
        changed = True
    return created, changed


async def run_source(
    session: Session,
    settings: Settings,
    source_key: str,
    *,
    max_items: int = 20,
    dry_run: bool = False,
    item_filter: Callable[[DiscoveredItem], bool] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, int | str | bool]:
    source = session.scalar(select(SourceRegistry).where(SourceRegistry.key == source_key))
    if source is None:
        raise ValueError(f"来源不存在: {source_key}")
    if not source.enabled:
        raise ValueError(f"来源未启用: {source_key}")
    if source.health_status == SourceHealth.PAUSED:
        raise SourceAccessBlockedError(f"来源已暂停: {source_key}")
    if max_items < 1:
        raise ValueError("采集数量须为正整数")

    run = CrawlRun(
        source_id=source.id,
        started_at=datetime.now(UTC),
        status=CrawlStatus.RUNNING,
    )
    if not dry_run:
        session.add(run)
        session.commit()

    fetched = parsed_count = new_count = changed_count = positions = 0
    skipped = []
    try:
        limits = httpx.Limits(max_connections=2, max_keepalive_connections=1)
        async with httpx.AsyncClient(
            headers={"User-Agent": settings.crawler_user_agent},
            timeout=httpx.Timeout(30),
            follow_redirects=True,
            limits=limits,
        ) as client:
            adapter = create_adapter(source.adapter_key, client)
            if isinstance(adapter, CampusJobs):
                adapter.state = deepcopy(source.crawl_state or {})
                adapter.should_stop = should_stop
                adapter.existing_ids = set(session.scalars(
                    select(RecruitmentBatch.source_batch_id).where(
                        RecruitmentBatch.source_id == source.id,
                        RecruitmentBatch.application_end_at >= datetime.now(UTC),
                    )
                ))
                adapter.known = {
                    (employer, title, education, end.astimezone(BEIJING).date().isoformat())
                    for employer, title, education, end in session.execute(
                        select(Position.employer_name, Position.title, Position.education,
                               RecruitmentBatch.application_end_at)
                        .join(RecruitmentBatch, Position.batch_id == RecruitmentBatch.id)
                        .join(SourceRegistry, RecruitmentBatch.source_id == SourceRegistry.id)
                        .where(SourceRegistry.key.in_(CAMPUS), SourceRegistry.id != source.id,
                               RecruitmentBatch.application_end_at >= datetime.now(UTC))
                    )
                }
            if isinstance(adapter, DirectoryJobs):
                adapter.state = deepcopy(source.crawl_state or {})
                adapter.prefer_official(session.execute(
                    select(SourceRegistry.key, RecruitmentBatch.year, RecruitmentBatch.title)
                    .join(RecruitmentBatch, RecruitmentBatch.source_id == SourceRegistry.id)
                    .where(SourceRegistry.key.in_(FEEDS.keys()), RecruitmentBatch.positions.any())
                ))
            min_interval = float(source.crawl_policy.get("min_interval_seconds", 0))
            if isinstance(adapter, OfficialJobs):
                adapter.interval = min_interval
                adapter.limit = settings.max_raw_document_bytes
                min_interval = 0  # 适配器按每次 HTTP 请求限速，包括栏目和附件
            items = await adapter.discover()
            if item_filter:
                items = list(filter(item_filter, items))
            items = items[:max_items]
            if not items and not (isinstance(adapter, CampusJobs) and not item_filter):
                raise ValueError("未发现可采集的公告，请检查来源页面和采集范围")
            for index, item in enumerate(items):
                if should_stop and should_stop():
                    if not dry_run:
                        run.status = CrawlStatus.SKIPPED
                        run.error_message = "服务停止，已保存采集进度"
                        run.fetched_count, run.parsed_count = fetched, parsed_count
                        run.new_count, run.changed_count = new_count, changed_count
                        run.finished_at = datetime.now(UTC)
                        session.commit()
                    break
                try:
                    payload = await adapter.fetch(item)
                except OutsideWindow:
                    continue
                except httpx.TransportError as exc:
                    if not isinstance(adapter, OfficialJobs) or not adapter.rolling:
                        raise
                    skipped.append(f"{item.title_hint}：{exc}")
                    continue
                except UnsupportedNotice as exc:
                    skipped.append(str(exc))
                    if not dry_run and isinstance(adapter, DirectoryJobs):
                        source.crawl_state = deepcopy(adapter.state)
                        session.commit()
                    continue
                fetched += 1
                if len(payload.body) > settings.max_raw_document_bytes:
                    raise ValueError(
                        f"原始响应超过限制: {len(payload.body)} bytes > "
                        f"{settings.max_raw_document_bytes} bytes"
                    )
                try:
                    parsed = await adapter.parse(payload)
                except ValueError as exc:
                    if not isinstance(adapter, OfficialJobs):
                        raise
                    skipped.append(f"{item.title_hint}：{exc}")
                    continue
                parsed_count += 1
                positions += len(parsed.positions)
                if dry_run:
                    if index < len(items) - 1 and min_interval > 0:
                        await asyncio.sleep(min_interval)
                    continue
                if isinstance(adapter, DirectoryJobs):
                    source.crawl_state = deepcopy(adapter.state)
                    run.fetched_count, run.parsed_count = fetched, parsed_count
                path, digest = _save_raw(settings, source.key, payload)
                existing_raw = session.scalar(
                    select(RawDocument).where(
                        RawDocument.source_id == source.id,
                        RawDocument.canonical_url == str(payload.canonical_url),
                        RawDocument.content_hash == digest,
                    )
                )
                version = getattr(adapter, "parser_version", None)
                if existing_raw is not None and existing_raw.parser_version == version:
                    # 相同快照不回写旧公告的时间窗口，但仍要让已存状态随时间推进。
                    batch = session.scalar(
                        select(RecruitmentBatch).where(
                            RecruitmentBatch.source_id == source.id,
                            RecruitmentBatch.source_batch_id == parsed.source_batch_id,
                        )
                    )
                    if batch is not None and (
                        not parsed.positions or batch.content_hash == digest
                    ):
                        status = effective_status(
                            batch.status, batch.application_start_at, batch.application_end_at,
                            datetime.now(UTC),
                        )
                        if batch.status != status:
                            batch.status = status
                            session.commit()
                            changed_count += 1
                        elif isinstance(adapter, DirectoryJobs):
                            session.commit()
                        if index < len(items) - 1 and min_interval > 0:
                            await asyncio.sleep(min_interval)
                        continue
                raw = existing_raw or RawDocument(
                    source_id=source.id,
                    source_url=str(payload.source_url),
                    canonical_url=str(payload.canonical_url),
                    fetched_at=payload.fetched_at,
                    http_status=payload.http_status,
                    content_type=payload.content_type,
                    content_hash=digest,
                    storage_path=str(path.relative_to(settings.raw_data_path.parent)),
                    parse_status="PARSED",
                )
                raw.parser_version = version
                session.add(raw)
                session.flush()
                created, changed = _upsert_recruitment(
                    session, source, parsed, raw, digest, reparse=existing_raw is not None
                )
                session.commit()
                new_count += int(created)
                changed_count += int(changed)
                if index < len(items) - 1 and min_interval > 0:
                    await asyncio.sleep(min_interval)
        if run.status == CrawlStatus.SKIPPED:
            return {"source": source_key, "interrupted": True, "positions": positions}
        if skipped and not parsed_count:
            raise ValueError("；".join(skipped)[:1500])
        if not dry_run:
            run.status = CrawlStatus.SUCCEEDED
            if skipped:
                run.error_type = "PartialImport"
                run.error_message = "部分公告已跳过：" + "；".join(skipped)[:1500]
            run.finished_at = datetime.now(UTC)
            run.fetched_count = fetched
            run.parsed_count = parsed_count
            run.new_count = new_count
            run.changed_count = changed_count
            source.last_success_at = run.finished_at
            if isinstance(adapter, CampusJobs):
                source.crawl_state = adapter.state
            source.health_status = SourceHealth.DEGRADED if skipped else SourceHealth.HEALTHY
            session.commit()
        return {
            "source": source_key,
            "dry_run": dry_run,
            "fetched": fetched,
            "parsed": parsed_count,
            "positions": positions,
            "skipped": len(skipped),
            "new": new_count,
            "changed": changed_count,
        }
    except Exception as exc:
        if not dry_run:
            session.rollback()
            persisted_run = session.get(CrawlRun, run.id)
            persisted_source = session.get(SourceRegistry, source.id)
            if persisted_run:
                persisted_run.fetched_count = fetched
                persisted_run.parsed_count = parsed_count
                persisted_run.new_count = new_count
                persisted_run.changed_count = changed_count
                persisted_run.status = (
                    CrawlStatus.SKIPPED
                    if isinstance(exc, SourceAccessBlockedError)
                    else CrawlStatus.FAILED
                )
                persisted_run.finished_at = datetime.now(UTC)
                persisted_run.error_type = type(exc).__name__
                persisted_run.error_message = str(exc)[:2000]
            if persisted_source:
                if isinstance(exc, SourceAccessBlockedError):
                    # Stop other feeds on the same shared portal after an access denial.
                    shared = []
                    if source_key in DIRECTORIES:
                        shared = list(DIRECTORIES)
                    elif source_key in CAMPUS:
                        shared = [key for key, feed in CAMPUS.items() if feed.index == CAMPUS[source_key].index]
                    elif source_key in FEEDS:
                        shared = [key for key, feed in FEEDS.items() if feed.index == FEEDS[source_key].index]
                    if shared:
                        for sibling in session.scalars(select(SourceRegistry).where(SourceRegistry.key.in_(shared))):
                            sibling.health_status = SourceHealth.PAUSED
                persisted_source.health_status = (
                    SourceHealth.PAUSED
                    if isinstance(exc, SourceAccessBlockedError)
                    else SourceHealth.DEGRADED
                )
            session.commit()
        raise
