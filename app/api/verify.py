"""Signed Passport: public verification and the tamper demo (docs/API.md section 4)."""
from __future__ import annotations

from typing import Optional, Union

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.dev import require_dev
from lib import db, signing

router = APIRouter(prefix="/api", tags=["verify"])

NOT_FOUND = "There is no signed Passport with this id."


class TamperBody(BaseModel):
    field: str = "avg_monthly_income_thb"
    value: Optional[Union[int, float]] = None


@router.get("/verify/{passport_id}")
def verify(passport_id: str, token: Optional[str] = None):
    """Public signature check: is this Passport id valid, yes or no.

    It never returns the Passport's contents. Those are read only through
    `GET /api/share/{token}`, which enforces expiry and revocation and logs every
    view. Returning them here would let a lender keep reading after the owner
    revoked the link, and read without leaving a trace. `token` is accepted for
    older callers and ignored.
    """
    with db.session_scope() as session:
        result = signing.verify_snapshot(session, passport_id)
    if result is None:
        raise HTTPException(404, NOT_FOUND)
    result["payload"] = None
    result["payload_included"] = False
    return result


@router.post("/dev/tamper/{passport_id}")
def tamper(passport_id: str, body: Optional[TamperBody] = None):
    """Demo only: edit one number in the stored copy so verification visibly fails."""
    require_dev()
    body = body or TamperBody()
    with db.session_scope() as session:
        try:
            result = signing.tamper(session, passport_id, body.field, body.value)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if result is None:
        raise HTTPException(404, NOT_FOUND)
    return result


@router.post("/dev/tamper/{passport_id}/restore")
def restore(passport_id: str):
    require_dev()
    with db.session_scope() as session:
        result = signing.restore(session, passport_id)
    if result is None:
        raise HTTPException(404, NOT_FOUND)
    return result
