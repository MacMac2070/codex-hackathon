"""Evidence: upload, list, and owner-only download of the original file.

`POST /api/evidence` saves the file, answers `202` straight away and runs the
pipeline in the background. The frontend polls `GET /api/evidence` until nothing
is `processing`.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from lib import db, matching, pipeline
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.api.evidence")

router = APIRouter(prefix="/api", tags=["evidence"])

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
IMAGE_AND_PDF_TYPES = ("application/pdf", "image/png", "image/jpeg", "image/webp")
TEXT_TYPES = ("text/csv", "text/plain")
TEXT_DECLARED_TYPES = TEXT_TYPES + ("application/csv", "application/vnd.ms-excel")
SOURCE_TYPES = (pipeline.BANK_SOURCE_TYPE, pipeline.PLATFORM_SOURCE_TYPE)


def _looks_like_text(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    for encoding in ("utf-8", "cp874"):  # cp874 covers Thai bank CSV exports
        try:
            data.decode(encoding)
            return True
        except UnicodeDecodeError:
            continue
    return False


def allowed_mime(filename: str, declared: Optional[str], data: bytes) -> Optional[str]:
    """The real content type if the file is one we accept, otherwise None.

    The file's first bytes decide for PDFs and images, so a renamed file cannot
    pass as something it is not.
    """
    by_content = pipeline.sniff_mime("", data[:16])
    if by_content in IMAGE_AND_PDF_TYPES:
        return by_content
    by_name = pipeline.sniff_mime(filename, b"")
    if by_name in IMAGE_AND_PDF_TYPES:
        return None  # named like a PDF or image, but the content is something else
    declared = (declared or "").split(";")[0].strip().lower()
    if (by_name in TEXT_TYPES or declared in TEXT_DECLARED_TYPES) and _looks_like_text(data):
        return by_name if by_name in TEXT_TYPES else "text/plain"
    return None


def evidence_to_dict(session, evidence: db.Evidence) -> dict:
    """One row of `GET /api/evidence`."""
    lines = session.query(db.IncomeLine).filter_by(evidence_id=evidence.id).all()
    if evidence.source_type == pipeline.BANK_SOURCE_TYPE:
        line_count = session.query(db.Credit).filter_by(evidence_id=evidence.id).count()
    else:
        line_count = len(lines)
    flags = list(evidence.tamper_flags or [])
    for line in lines:
        flags.extend(line.flags or [])
    return {
        "id": evidence.id,
        "source_type": evidence.source_type,
        "source_name": evidence.source_name,
        "filename": evidence.filename,
        "status": evidence.status,
        "period_start": evidence.period_start,
        "period_end": evidence.period_end,
        "uploaded_at": evidence.uploaded_at,
        "line_count": line_count,  # income lines, or bank credits for a statement
        "error": evidence.error,
        "used_fallback": bool(evidence.used_fallback),
        "tamper_score": evidence.tamper_score,
        "flags": list(matching.ordered_flags(flags)),
        "tamper_notes": list(evidence.tamper_notes or []),  # addition: plain-language signals
    }


@router.post("/evidence", status_code=202)
def upload_evidence(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    source_type: Optional[str] = Form(None),
):
    source_type = (source_type or "").strip() or None
    if source_type is not None and source_type not in SOURCE_TYPES:
        raise HTTPException(
            422, "source_type must be 'bank_statement' or 'platform_screenshot', or left out."
        )

    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(400, "The file is empty. Please choose a file with content.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "The file is too large. The limit is 10 MB.")

    filename = pipeline.display_filename(file.filename)
    mime = allowed_mime(filename, file.content_type, data)
    if mime is None:
        raise HTTPException(
            415, "This file type is not supported. Please upload a PDF, PNG, JPEG, WebP or CSV file."
        )

    try:
        # Committed before the background task starts, so the task can find the row.
        with db.session_scope() as session:
            evidence = pipeline.create_evidence(
                session,
                filename=filename,
                data=data,
                mime=mime,
                source_type=source_type,
                worker_id=DEMO_WORKER_ID,
            )
            evidence_id = evidence.id
    except pipeline.ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc

    background.add_task(pipeline.process_evidence, evidence_id)
    return JSONResponse({"evidence_id": evidence_id, "status": "processing"}, status_code=202)


@router.get("/evidence")
def list_evidence():
    with db.session_scope() as session:
        rows = (
            session.query(db.Evidence)
            .filter(db.Evidence.worker_id == DEMO_WORKER_ID)
            .order_by(db.Evidence.uploaded_at.desc(), db.Evidence.filename, db.Evidence.id)
            .all()
        )
        return {"items": [evidence_to_dict(session, row) for row in rows]}


@router.get("/evidence/{evidence_id}/file")
def download_evidence_file(evidence_id: str):
    """The original file. Owner only: this URL is never sent to a verifier."""
    with db.session_scope() as session:
        evidence = session.get(db.Evidence, evidence_id)
        if evidence is None or evidence.worker_id != DEMO_WORKER_ID:
            raise HTTPException(404, "This evidence does not exist.")
        path = pipeline.evidence_path(evidence)  # None if missing or outside the uploads folder
        filename = evidence.filename
    if path is None:
        raise HTTPException(404, "There is no file stored for this evidence.")
    with path.open("rb") as handle:
        media_type = pipeline.sniff_mime(filename, handle.read(16))
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        content_disposition_type="inline",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )
