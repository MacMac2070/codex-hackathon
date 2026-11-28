"""Chat API: the front door (docs/API.md section 2)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.evidence import MAX_UPLOAD_BYTES, allowed_mime
from lib import chat, clock, config, db, ledger, messages, pipeline
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["chat"])

MAX_PAGE = 200


class SendBody(BaseModel):
    text: str = Field(min_length=1, max_length=chat.MAX_TEXT)


class ActionBody(BaseModel):
    action: str = Field(min_length=1, max_length=200)
    message_id: Optional[int] = None


class DecideBody(BaseModel):
    decision: str


def _raise(exc: chat.ChatError):
    raise HTTPException(exc.status_code, exc.message) from exc


@router.get("/chat/messages")
def list_messages(after: int = 0):
    with db.session_scope() as session:
        worker = db.ensure_demo_worker(session)
        # The bot speaks first: an empty chat opens with the consent message.
        if session.query(db.ChatMessage).filter_by(worker_id=worker.id).count() == 0:
            chat.send_consent_request(session, worker.id)
        rows = (
            session.query(db.ChatMessage)
            .filter(db.ChatMessage.worker_id == worker.id, db.ChatMessage.id > max(after, 0))
            .order_by(db.ChatMessage.id)
            .limit(MAX_PAGE)
            .all()
        )
        return {
            "items": [messages.message_to_dict(row) for row in rows],
            "worker": {"consented": bool(worker.consented_at), "language": worker.language},
        }


@router.post("/chat/send")
def send(body: SendBody):
    parsed = None
    answer = None
    if config.llm_enabled():
        # Any model call happens here, before the transaction that records the message.
        text = body.text.strip()[: chat.MAX_TEXT]
        with db.session_scope() as session:
            today = clock.today_bkk(session)
            consented = chat.is_consented(session, DEMO_WORKER_ID)
        parsed = chat.parse_text(text, today)
        if consented and parsed.intent == "unknown":
            # A free-form question: let the model answer from the ledger (numbers are checked).
            with db.session_scope() as session:
                context = ledger.ai_context(session, DEMO_WORKER_ID)
            answer = chat.answer_question(text, context)
    try:
        with db.session_scope() as session:
            chat.handle_text(session, body.text, DEMO_WORKER_ID, parsed=parsed, answer=answer)
    except chat.ChatError as exc:
        _raise(exc)
    return {"ok": True}


@router.post("/chat/action")
def action(body: ActionBody):
    try:
        with db.session_scope() as session:
            chat.handle_action(session, body.action, DEMO_WORKER_ID)
    except chat.ChatError as exc:
        _raise(exc)
    return {"ok": True}


@router.post("/chat/upload", status_code=202)
def upload(background: BackgroundTasks, file: UploadFile = File(...)):
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(400, "The file is empty. Please choose a file with content.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "The file is too large. The limit is 10 MB.")
    declared = (file.content_type or "").lower()

    if declared.startswith("audio/"):
        # Transcribe first, outside any transaction, then record the result.
        transcript = chat.transcribe(data, declared) if config.llm_enabled() else None
        with db.session_scope() as session:
            chat.handle_audio(session, worker_id=DEMO_WORKER_ID, transcript=transcript)
        return JSONResponse({"evidence_id": None, "status": "done"}, status_code=202)

    filename = pipeline.display_filename(file.filename)
    mime = allowed_mime(filename, file.content_type, data)
    if mime is None:
        raise HTTPException(415, "This file type is not supported. Please send a PDF, PNG, JPEG, WebP or CSV file.")
    try:
        # Committed before the background task starts, so the task can find the row.
        with db.session_scope() as session:
            evidence = chat.handle_file(session, filename=filename, data=data, mime=mime, worker_id=DEMO_WORKER_ID)
            evidence_id = evidence.id
    except chat.ChatError as exc:
        if exc.status_code == 403:
            # Keep the consent prompt that was just posted, then report the refusal.
            with db.session_scope() as session:
                if not chat.is_consented(session, DEMO_WORKER_ID) and not _has_consent_prompt(session):
                    chat.send_consent_request(session, DEMO_WORKER_ID)
        _raise(exc)
    except pipeline.ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    background.add_task(pipeline.process_evidence, evidence_id)
    return JSONResponse({"evidence_id": evidence_id, "status": "processing"}, status_code=202)


def _has_consent_prompt(session) -> bool:
    last = (
        session.query(db.ChatMessage)
        .filter_by(worker_id=DEMO_WORKER_ID, sender="bot")
        .order_by(db.ChatMessage.id.desc())
        .first()
    )
    replies = (last.payload or {}).get("quick_replies") if last else None
    return bool(replies) and any(r.get("action") == "consent_agree" for r in replies)


@router.post("/actions/{action_id}/decide")
def decide(action_id: str, body: DecideBody):
    try:
        with db.session_scope() as session:
            status = chat.decide(session, action_id, body.decision, DEMO_WORKER_ID)
    except chat.ChatError as exc:
        if exc.status_code == 410:
            # Persist the "expired" state that decide() set before raising.
            with db.session_scope() as session:
                pending = session.get(db.PendingAction, action_id)
                if pending is not None and pending.status == "pending":
                    pending.status = "expired"
                    chat._set_approval_status(session, action_id, "expired")
        _raise(exc)
    return {"status": status}
