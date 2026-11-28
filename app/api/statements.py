"""Monthly income statements as PDF (docs/API.md section 6)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from lib import db, statement_pdf
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["statements"])


@router.get("/statements")
def list_statements():
    with db.session_scope() as session:
        return {"items": statement_pdf.list_statements(session, DEMO_WORKER_ID)}


@router.get("/statement/{month}.pdf")
def statement(month: str):
    try:
        with db.session_scope() as session:
            pdf = statement_pdf.build_statement(session, month, DEMO_WORKER_ID)
    except statement_pdf.StatementError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="income-statement-{month}.pdf"',
            "Cache-Control": "private, no-store",
        },
    )
