import hashlib
import hmac
import json
from pathlib import Path, PureWindowsPath
import re
import secrets
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.crawlers.national_exam import is_primary_announcement
from app.db.session import get_db
from app.importers.local_workbook import LocalBatch, XLSX, import_local_workbook, template
from app.importers.national_exam_positions import import_national_exam_positions
from app.importers.state_grid_pdf import import_state_grid_pdf
from app.services.ingestion import run_source


router = APIRouter(prefix="/api/imports", tags=["岗位导入"])
SECRET = secrets.token_bytes(32)
IMPORT_LOCK = Lock()
CRAWL_LOCK = Lock()
LIMIT = 32 * 1024 * 1024


@router.get("/template")
def download_template() -> Response:
    return Response(template(), media_type=XLSX, headers={
        "Content-Disposition": 'attachment; filename="examdesk-template.xlsx"'
    })


@router.post("/national-announcement")
async def national_announcement(
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    action: Annotated[Literal["sync"], Header(alias="X-ExamDesk-Action")],
) -> dict:
    if not CRAWL_LOCK.acquire(blocking=False):
        raise HTTPException(409, "公告正在更新，请稍后刷新")
    try:
        return await run_source(
            session, settings, "national_civil_service", max_items=1,
            item_filter=is_primary_announcement,
        )
    except Exception as exc:
        raise HTTPException(502, "国考公告同步失败，请在系统状态中查看采集记录") from exc
    finally:
        CRAWL_LOCK.release()


def _load(session, settings, path, options, dry_run):
    if path.suffix.lower() == ".xls":
        batch = options.get("batch_source_id")
        if options.keys() - {"batch_source_id"} or (batch is not None and not isinstance(batch, str)):
            raise ValueError("请选择有效的国考批次")
        return import_national_exam_positions(
            session, settings, path, batch_source_id=batch, dry_run=dry_run
        )
    if path.suffix.lower() == ".pdf":
        if options:
            raise ValueError("江西科晨 PDF 会自动识别批次，无需指定参数")
        return import_state_grid_pdf(session, settings, path, dry_run=dry_run)
    metadata = LocalBatch.model_validate(options)
    return import_local_workbook(session, settings, path, metadata, dry_run=dry_run)


@router.post("/{step}")
def import_positions(
    step: Literal["preview", "confirm"],
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    file: UploadFile,
    options: Annotated[str, Form()] = "{}",
    token: Annotated[str, Form()] = "",
) -> dict:
    name = file.filename or ""
    if (not name or len(name) > 150 or PureWindowsPath(name).is_reserved()
            or re.search(r'[\\/:*?"<>|\x00-\x1f]', name)):
        raise HTTPException(422, "请使用简短的文件名，不能包含目录或特殊符号")
    if Path(name).suffix.lower() not in {".xls", ".pdf", ".xlsx"}:
        raise HTTPException(422, "仅支持 XLS、PDF 或 XLSX 文件")
    if file.size is not None and file.size > LIMIT:
        raise HTTPException(413, "文件超过 32 MB，请拆分后再上传")
    body = file.file.read(LIMIT + 1)
    if not body or len(body) > LIMIT:
        raise HTTPException(422, "请选择非空且不超过 32 MB 的文件")
    try:
        fields = json.loads(options)
        if not isinstance(fields, dict):
            raise ValueError("批次信息格式错误")
    except ValueError as exc:
        raise HTTPException(422, "批次信息格式错误") from exc

    # No server-side upload cache. Recheck the file, batch and database comparison
    # under the same lock on confirmation, so a stale preview can't authorize a write.
    with TemporaryDirectory(prefix="examdesk-") as folder, IMPORT_LOCK:
        path = Path(folder) / name
        path.write_bytes(body)
        try:
            preview = _load(session, settings, path, fields, dry_run=True)
            message = json.dumps([name, fields, preview], sort_keys=True).encode()
            expected = hmac.new(SECRET, message, hashlib.sha256).hexdigest()
            if step == "preview":
                return {**preview, "token": expected}
            if not hmac.compare_digest(token.encode(), expected.encode()):
                raise HTTPException(409, "文件、批次或岗位数据已变更，请重新预览")
            return _load(session, settings, path, fields, dry_run=False)
        except HTTPException:
            raise
        except ValidationError as exc:
            raise HTTPException(422, "请核对批次名称、年度、类别、公告链接和报名起止时间") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)[:500]) from exc
        except SQLAlchemyError as exc:
            session.rollback()
            raise HTTPException(409, "数据库写入冲突，请核对批次并重新预览") from exc
        except Exception as exc:
            raise HTTPException(422, "文件无法读取，请确认格式正确、未加密且符合模板") from exc
