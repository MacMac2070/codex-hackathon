"""Real LINE bot adapter (optional).

The /chat simulator and this adapter share `lib.chat`: a LINE event is turned
into the same handler calls, and the bot messages that result are converted into
LINE messages. Without `LINE_CHANNEL_SECRET` and `LINE_CHANNEL_ACCESS_TOKEN` the
webhook answers 503 and nothing else changes.

Replies are preferred over push messages (replies are free; push messages count
against the channel's monthly quota). Files are downloaded as soon as they
arrive, because LINE deletes message content after a while.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session

from lib import chat, config, db, messages, pipeline
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.line")

MAX_REPLY_MESSAGES = 5
_PUSH_POINTER = "line_last_pushed_id"


class LineError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def verify_signature(body: bytes, signature: Optional[str], secret: Optional[str] = None) -> bool:
    """Check the X-Line-Signature header against the RAW request body."""
    from linebot.v3.webhook import SignatureValidator

    secret = secret if secret is not None else config.LINE_CHANNEL_SECRET
    if not secret or not signature:
        return False
    try:
        return bool(SignatureValidator(secret).validate(body.decode("utf-8"), signature))
    except Exception:  # noqa: BLE001 - any failure means the request is not trusted
        return False


# --- Converting our messages to LINE messages -------------------------------


def _t(value, lang: str) -> str:
    if isinstance(value, dict):
        return str(value.get(lang) or value.get("en") or value.get("th") or "")
    return "" if value is None else str(value)


def _absolute(url: str) -> str:
    return url if url.startswith("http") else f"{config.BASE_URL}{url}"


def _quick_reply(items: list[dict], lang: str):
    from linebot.v3.messaging import PostbackAction, QuickReply, QuickReplyItem

    replies = []
    for item in items[:13]:  # LINE allows at most 13 quick replies
        label = _t(item.get("label"), lang)
        replies.append(QuickReplyItem(action=PostbackAction(label=label[:20], data=item["action"][:300], display_text=label[:300])))
    return QuickReply(items=replies) if replies else None


def _row(label: str, value: str) -> dict:
    return {
        "type": "box",
        "layout": "horizontal",
        "contents": [
            {"type": "text", "text": label or " ", "size": "sm", "color": "#666666", "flex": 5, "wrap": True},
            {"type": "text", "text": value or " ", "size": "sm", "color": "#111111", "align": "end", "flex": 4, "wrap": True},
        ],
    }


def _bubble(title: str, subtitle: str, rows: list[dict], total: Optional[dict], note: str, buttons: list[dict]) -> dict:
    body: list[dict] = [{"type": "text", "text": title or " ", "weight": "bold", "size": "lg", "wrap": True}]
    if subtitle:
        body.append({"type": "text", "text": subtitle, "size": "sm", "color": "#666666", "wrap": True})
    body.append({"type": "separator", "margin": "md"})
    body.append({"type": "box", "layout": "vertical", "margin": "md", "spacing": "sm", "contents": rows or [_row(" ", " ")]})
    if total:
        body.append({"type": "separator", "margin": "md"})
        body.append(_row(total["label"], total["value"]))
    if note:
        body.append({"type": "text", "text": note, "size": "xs", "color": "#888888", "wrap": True, "margin": "md"})
    bubble: dict = {"type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": body}}
    if buttons:
        bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm", "contents": buttons}
    return bubble


def _flex(alt_text: str, bubble: dict):
    from linebot.v3.messaging import FlexContainer, FlexMessage

    return FlexMessage(alt_text=(alt_text or "TangTua AI")[:400], contents=FlexContainer.from_dict(bubble))


def to_line_messages(items: list[dict], lang: str = "th") -> list:
    """Convert chat messages (docs/API.md section 2) into LINE message objects."""
    from linebot.v3.messaging import TextMessage

    out = []
    for item in items:
        if item.get("sender") != "bot":
            continue
        kind, payload = item.get("kind"), item.get("payload") or {}
        if kind in ("text", "status"):
            out.append(TextMessage(text=_t(payload.get("text"), lang)[:5000] or " ", quick_reply=_quick_reply(payload.get("quick_replies") or [], lang)))
        elif kind == "payment":
            recorded = "บันทึกให้อัตโนมัติ" if lang == "th" else "recorded automatically"
            out.append(TextMessage(text=f"{messages.money(payload.get('amount_thb', 0))} · {_t(payload.get('source'), lang)} · {payload.get('time', '')} · {recorded}"))
        elif kind == "card":
            rows = [_row(_t(r.get("label"), lang), _t(r.get("value_b"), lang) or _t(r.get("value"), lang)) for r in payload.get("rows", [])]
            total = payload.get("total")
            buttons = []
            for button in payload.get("buttons", [])[:4]:
                label = _t(button.get("label"), lang)[:40]
                if button.get("url"):
                    buttons.append({"type": "button", "style": "primary", "height": "sm", "action": {"type": "uri", "label": label, "uri": _absolute(button["url"])}})
                elif button.get("action"):
                    buttons.append({"type": "button", "style": "secondary", "height": "sm", "action": {"type": "postback", "label": label, "data": button["action"], "displayText": label}})
            out.append(
                _flex(
                    _t(payload.get("title"), lang),
                    _bubble(
                        _t(payload.get("title"), lang),
                        _t(payload.get("subtitle"), lang),
                        rows,
                        {"label": _t(total.get("label"), lang), "value": _t(total.get("value"), lang)} if total else None,
                        _t(payload.get("note"), lang),
                        buttons,
                    ),
                )
            )
        elif kind == "approval":
            rows = [_row(_t(r.get("label"), lang), _t(r.get("value_b"), lang) or _t(r.get("value"), lang)) for r in payload.get("rows", [])]
            buttons = []
            if payload.get("status") == "pending":
                for button in payload.get("buttons", []):
                    label = _t(button.get("label"), lang)[:40]
                    buttons.append(
                        {
                            "type": "button",
                            "style": "primary" if button.get("decision") == "yes" else "secondary",
                            "height": "sm",
                            "action": {"type": "postback", "label": label, "data": f"decide:{payload['action_id']}:{button['decision']}", "displayText": label},
                        }
                    )
            out.append(_flex(_t(payload.get("title"), lang), _bubble(_t(payload.get("title"), lang), "", rows, None, "", buttons)))
    return out


def _limit(line_messages: list) -> list:
    """LINE accepts at most five messages per call: keep the last five."""
    return line_messages[-MAX_REPLY_MESSAGES:]


# --- Sending ----------------------------------------------------------------


def _api_client():
    from linebot.v3.messaging import ApiClient, Configuration

    return ApiClient(Configuration(access_token=config.LINE_CHANNEL_ACCESS_TOKEN))


def _new_bot_messages(session: Session, worker_id: str, after_id: int) -> list[dict]:
    rows = (
        session.query(db.ChatMessage)
        .filter(db.ChatMessage.worker_id == worker_id, db.ChatMessage.id > after_id, db.ChatMessage.sender == "bot")
        .order_by(db.ChatMessage.id)
        .all()
    )
    return [messages.message_to_dict(row) for row in rows]


def _last_id(session: Session, worker_id: str) -> int:
    row = session.query(db.ChatMessage).filter_by(worker_id=worker_id).order_by(db.ChatMessage.id.desc()).first()
    return row.id if row else 0


def _set_pointer(session: Session, value: int) -> None:
    row = session.get(db.Setting, _PUSH_POINTER)
    if row is None:
        session.add(db.Setting(key=_PUSH_POINTER, value=str(value)))
    else:
        row.value = str(value)
    session.flush()


def push_unsent(session: Session, worker_id: str = DEMO_WORKER_ID) -> int:
    """Push bot messages the LINE user has not received yet (proactive messages)."""
    if not config.line_enabled():
        return 0
    worker = session.get(db.Worker, worker_id)
    if worker is None or not worker.line_user_id:
        return 0
    pointer = session.get(db.Setting, _PUSH_POINTER)
    after = int(pointer.value) if pointer else _last_id(session, worker_id)
    if pointer is None:
        _set_pointer(session, after)
        return 0
    pending = _new_bot_messages(session, worker_id, after)
    if not pending:
        return 0
    from linebot.v3.messaging import MessagingApi, PushMessageRequest

    line_messages = _limit(to_line_messages(pending, worker.language or "th"))
    if line_messages:
        with _api_client() as client:
            MessagingApi(client).push_message(PushMessageRequest(to=worker.line_user_id, messages=line_messages))
    _set_pointer(session, pending[-1]["id"])
    return len(line_messages)


# --- Receiving --------------------------------------------------------------


def _download(message_id: str) -> bytes:
    from linebot.v3.messaging import MessagingApiBlob

    with _api_client() as client:
        return bytes(MessagingApiBlob(client).get_message_content(message_id=message_id))


def _handle_event(session: Session, event, worker_id: str, background: list[str]) -> None:
    from linebot.v3.webhooks import (
        AudioMessageContent,
        FileMessageContent,
        FollowEvent,
        ImageMessageContent,
        MessageEvent,
        PostbackEvent,
        TextMessageContent,
    )

    if isinstance(event, FollowEvent):
        if not chat.is_consented(session, worker_id):
            chat.send_consent_request(session, worker_id)
        return
    if isinstance(event, PostbackEvent):
        data = event.postback.data or ""
        if data.startswith("decide:"):
            _, action_id, decision = data.split(":", 2)
            chat.decide(session, action_id, decision, worker_id)
        else:
            chat.handle_action(session, data, worker_id)
        return
    if not isinstance(event, MessageEvent):
        return
    content = event.message
    if isinstance(content, TextMessageContent):
        chat.handle_text(session, content.text, worker_id)
    elif isinstance(content, AudioMessageContent):
        chat.handle_audio(session, data=_download(content.id), mime="audio/m4a", worker_id=worker_id)
    elif isinstance(content, (ImageMessageContent, FileMessageContent)):
        data = _download(content.id)
        filename = getattr(content, "file_name", None) or f"line-{content.id}.jpg"
        mime = pipeline.sniff_mime(filename, data[:16])
        evidence = chat.handle_file(session, filename=filename, data=data, mime=mime, worker_id=worker_id)
        background.append(evidence.id)


def handle_webhook(body: bytes, signature: Optional[str]) -> list[str]:
    """Process one webhook call. Returns evidence ids to process in the background.

    Raises LineError(503) when LINE is not configured and LineError(400) on a bad
    signature. The signature is checked against the raw body before anything else.
    """
    if not config.line_enabled():
        raise LineError(503, "The LINE bot is not configured. Use the /chat simulator instead.")
    if not verify_signature(body, signature):
        raise LineError(400, "Invalid LINE signature.")
    from linebot.v3 import WebhookParser
    from linebot.v3.messaging import MessagingApi, ReplyMessageRequest

    events = WebhookParser(config.LINE_CHANNEL_SECRET).parse(body.decode("utf-8"), signature)
    background: list[str] = []
    for event in events:
        with db.session_scope() as session:
            worker = db.ensure_demo_worker(session)
            user_id = getattr(getattr(event, "source", None), "user_id", None)
            if user_id and worker.line_user_id != user_id:
                worker.line_user_id = user_id  # the single demo worker follows the latest LINE user
            before = _last_id(session, worker.id)
            try:
                _handle_event(session, event, worker.id, background)
            except chat.ChatError as exc:
                logger.info("LINE event declined: %s", exc.message)
                if exc.status_code != 403:  # the consent prompt was already posted for 403
                    messages.text(session, exc.message, exc.message, None, worker.id)
            replies = _limit(to_line_messages(_new_bot_messages(session, worker.id, before), worker.language or "th"))
            reply_token = getattr(event, "reply_token", None)
            if replies and reply_token:
                with _api_client() as client:
                    MessagingApi(client).reply_message(ReplyMessageRequest(reply_token=reply_token, messages=replies))
            _set_pointer(session, _last_id(session, worker.id))
    return background
