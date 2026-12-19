from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.db import get_db
from app.models import Statement
from app.parsers.base import decode_csv_text
from app.schemas import BulkStatementImportResponse, MissingStatementsResponse, StatementOut
from app.services.reconciliation import compute_missing_statements, import_statement_files

router = APIRouter(prefix="/api/statements", tags=["statements"])


def _format_archived_name(archived_path: str | None) -> str | None:
    if not archived_path:
        return None
    p = Path(archived_path)
    try:
        return str(p.resolve().relative_to(Path(settings.statements_dir).resolve()))
    except ValueError:
        return f"{p.parent.name}/{p.name}" if p.parent.name else p.name


@router.post("/import", response_model=BulkStatementImportResponse)
async def bulk_import_statements(
    files: list[UploadFile] = File(..., description="One or more PDF or official CSV statements"),
    force: bool = Form(default=False, description="Re-reconcile even if the exact file SHA-256 was already imported"),
    db: Session = Depends(get_db),
) -> BulkStatementImportResponse:
    if not files:
        raise HTTPException(status_code=400, detail="Upload at least one statement file")

    loaded: list[tuple[str, bytes]] = []
    for f in files:
        raw = await f.read()
        loaded.append((f.filename or "statement", raw))

    return import_statement_files(db, loaded, archive=True, force=force)


@router.get("/missing", response_model=MissingStatementsResponse)
def get_missing_statements(db: Session = Depends(get_db)) -> MissingStatementsResponse:
    return compute_missing_statements(db)


@router.get("", response_model=list[StatementOut])
def list_statements(
    account_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    db: Session = Depends(get_db),
) -> list[StatementOut]:
    stmt = (
        select(Statement)
        .options(joinedload(Statement.account))
        .order_by(desc(Statement.statement_date), desc(Statement.imported_at))
    )
    if account_id:
        stmt = stmt.where(Statement.account_id == account_id)

    rows = db.execute(stmt.limit(limit)).scalars().all()
    return [
        StatementOut(
            id=r.id,
            account_id=r.account_id,
            account_name=r.account.display_name,
            file_sha256=r.file_sha256,
            original_filename=r.original_filename,
            archived_path=r.archived_path,
            archived_name=_format_archived_name(r.archived_path),
            parser_name=r.parser_name,
            statement_date=r.statement_date,
            period_start=r.period_start,
            period_end=r.period_end,
            ending_balance_minor=r.ending_balance_minor,
            tx_total=r.tx_total,
            tx_matched=r.tx_matched,
            tx_inserted=r.tx_inserted,
            tx_superseded=r.tx_superseded,
            imported_at=r.imported_at,
        )
        for r in rows
    ]


@router.get("/{statement_id}/file")
def get_statement_file(
    statement_id: uuid.UUID,
    download: bool = Query(default=False, description="Force download of untouched original bytes"),
    db: Session = Depends(get_db),
) -> Response:
    """Serve the archived origin PDF or CSV statement file inline (or as a raw download)."""
    stmt = db.get(Statement, statement_id)
    if stmt is None or not stmt.archived_path:
        raise HTTPException(status_code=404, detail="Statement file not found")

    base_dir = Path(settings.statements_dir).resolve()
    file_path = Path(stmt.archived_path).resolve()
    if not file_path.is_relative_to(base_dir) or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Archived file missing on disk")

    filename = file_path.name
    quoted_name = quote(filename)
    ext = file_path.suffix.lower()

    if download:
        media = "application/pdf" if ext == ".pdf" else "text/csv"
        return FileResponse(
            file_path,
            media_type=media,
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted_name}"},
        )

    if ext == ".pdf":
        return FileResponse(
            file_path,
            media_type="application/pdf",
            headers={"Content-Disposition": f"inline; filename*=UTF-8''{quoted_name}"},
        )

    # Inline CSV preview: transcode CP932/Shift-JIS -> UTF-8 so Japanese text renders cleanly in browser
    text = decode_csv_text(file_path.read_bytes(), {})
    return Response(
        content=text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quoted_name}"},
    )
