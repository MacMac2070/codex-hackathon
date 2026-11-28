"""Who is signed in (always the demo worker), consent and contact preferences."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from lib import chat, clock, config, db, nudges
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["me"])


class ConsentBody(BaseModel):
    agree: bool


class ContactBody(BaseModel):
    consent: bool
    paused_until: Optional[str] = None
    nudge_level: Optional[str] = None


@router.get("/me")
def me():
    with db.session_scope() as session:
        worker = db.ensure_demo_worker(session)
        return {
            "worker": {
                "display_name": worker.display_name,
                "language": worker.language,
                "consented_at": worker.consented_at,
                "contact_consent_at": worker.contact_consent_at,
                "paused_until": worker.paused_until,
                "nudge_level": worker.nudge_level,
            },
            "llm_enabled": config.llm_enabled(),
            "llm_model": config.OPENAI_MODEL if config.llm_enabled() else None,
            "line_enabled": config.line_enabled(),
            "clock": {"now_bkk": clock.now_bkk(session).isoformat(timespec="minutes")},
        }


@router.post("/consent")
def consent(body: ConsentBody):
    if not body.agree:
        raise HTTPException(422, "Consent is recorded only when agree is true.")
    with db.session_scope() as session:
        if not chat.is_consented(session, DEMO_WORKER_ID):
            chat._agree(session, DEMO_WORKER_ID)
        return {"consented_at": session.get(db.Worker, DEMO_WORKER_ID).consented_at}


@router.post("/contact")
def contact(body: ContactBody):
    if body.nudge_level is not None and body.nudge_level not in ("less", "normal", "more"):
        raise HTTPException(422, "nudge_level must be one of: less, normal, more.")
    with db.session_scope() as session:
        try:
            result = nudges.set_contact(session, body.consent, body.paused_until, DEMO_WORKER_ID)
        except ValueError as exc:
            raise HTTPException(422, "paused_until must be an ISO 8601 timestamp.") from exc
        if body.nudge_level is not None:
            session.get(db.Worker, DEMO_WORKER_ID).nudge_level = body.nudge_level
        result["nudge_level"] = session.get(db.Worker, DEMO_WORKER_ID).nudge_level
        return result
