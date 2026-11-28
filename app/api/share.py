"""Share links: create, list with access logs, verifier view, revoke."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from lib import config, db, share
from lib import passport as passport_lib
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["share"])


class ShareCreateBody(BaseModel):
    # Checked by hand in `lib.share` so every message is plain and consistent.
    recipient_name: Any = None
    expires_in_days: Any = share.DEFAULT_DAYS


@router.post("/share")
def create_share(body: ShareCreateBody):
    try:
        with db.session_scope() as session:
            grant, token = share.create_grant(
                session, body.recipient_name, body.expires_in_days, DEMO_WORKER_ID
            )
            return {
                "token": token,  # shown once; only its hash is stored
                "url": f"{config.BASE_URL}/share/{token}",
                "expires_at": grant.expires_at,
                "id": grant.id,
            }
    except share.ShareError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/share")
def list_shares():
    with db.session_scope() as session:
        return {"items": share.list_grants(session, DEMO_WORKER_ID)}


@router.get("/share/{token}")
def view_share(token: str):
    """Verifier view: the Passport without file links. Every view is logged."""
    try:
        with db.session_scope() as session:
            grant = share.resolve(session, token)
            passport = passport_lib.build_passport(session, grant.worker_id, for_verifier=True)
            share.record_view(session, grant)
            return {
                **passport,
                "share": {
                    "recipient_name": grant.recipient_name,
                    "expires_at": grant.expires_at,
                },
            }
    except share.ShareNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except share.ShareGone as exc:
        raise HTTPException(410, str(exc)) from exc


@router.post("/share/{token_or_id}/revoke")
def revoke_share(token_or_id: str):
    try:
        with db.session_scope() as session:
            grant = share.revoke(session, token_or_id)
            return {"revoked_at": grant.revoked_at}
    except share.ShareNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
