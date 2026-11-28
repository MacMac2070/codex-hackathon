"""Signed Passport: public verification and the tamper demo (docs/API.md section 4)."""
from __future__ import annotations

from typing import Optional, Union

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.dev import require_dev
from lib import db, share, signing

router = APIRouter(prefix="/api", tags=["verify"])

NOT_FOUND = "There is no signed Passport with this id."


class TamperBody(BaseModel):
    field: str = "avg_monthly_income_thb"
    value: Optional[Union[int, float]] = None


@router.get("/verify/{passport_id}")
def verify(passport_id: str, token: Optional[str] = None):
    """Public signature check.

    Anyone may check that a Passport id is valid, but the Passport's contents
    (`payload`) are returned only with a share token that is still live. Without
    that, a lender could keep reading a Passport after the owner revoked the link.
    """
    with db.session_scope() as session:
        result = signing.verify_snapshot(session, passport_id)
        if result is None:
            raise HTTPException(404, NOT_FOUND)
        allowed = False
        if token:
            try:
                grant = share.resolve(session, token)
                snapshot = session.get(db.PassportSnapshot, passport_id)
                allowed = snapshot is not None and snapshot.worker_id == grant.worker_id
            except (share.ShareNotFound, share.ShareGone):
                allowed = False
        if not allowed:
            result["payload"] = None
        result["payload_included"] = allowed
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
