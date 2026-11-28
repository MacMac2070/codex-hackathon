"""Nudges: list them and act on their buttons (docs/API.md section 6)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from lib import db, nudges
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["nudges"])


class ActBody(BaseModel):
    action: str = Field(min_length=1, max_length=40)


@router.get("/nudges")
def list_nudges():
    with db.session_scope() as session:
        return {"items": nudges.list_nudges(session, DEMO_WORKER_ID)}


@router.post("/nudges/{nudge_id}/act")
def act(nudge_id: str, body: ActBody):
    """The owner pressed a button. Extending a link happens only here, after that tap."""
    try:
        with db.session_scope() as session:
            return {"status": nudges.act(session, nudge_id, body.action, DEMO_WORKER_ID)}
    except nudges.NudgeError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


@router.post("/nudges/{nudge_id}/dismiss")
def dismiss(nudge_id: str):
    try:
        with db.session_scope() as session:
            return {"status": nudges.dismiss(session, nudge_id, DEMO_WORKER_ID)}
    except nudges.NudgeError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
