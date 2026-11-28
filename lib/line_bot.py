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

from lib import agent, chat, config, db, messages, pipeline
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("ruam.line")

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

    return FlexMessage(alt_text=(alt_text or "Ruam")[:400], contents=FlexContainer.from_dict(bubble))


def to_line_messages(items: list[dict], lang: str = "th") -> list:
    """Convert chat messages (docs/API.md section 2) into LINE message objects."""
    from linebot.v3.messaging import TextMessage

    out = []
    for item in items:
        if item.get("sender") != "bot":
            continue
        kind, payload = item.get("kind"), item.get("payload") or {}
        if kind == "status" and payload.get("state") == "ai":
            # "AI chose: ..." lines help on the web; in LINE they would use up the
            # five messages a reply may carry, so the result is sent on its own.
            continue
        if kind == "payment_request":
            amount = messages.money(payload.get("amount_thb", 0))
            label = "เปิดหน้าจ่ายเงินของลูกค้า" if lang == "th" else "Open the customer's pay screen"
            button = {"type": "button", "style": "primary", "height": "sm", "action": {"type": "uri", "label": label[:40], "uri": _absolute(f"/pay/{payload.get('charge_id', '')}")}}
            title = _t(payload.get("title"), lang)
            into = _t(payload.get("account"), lang)
            subtitle = f"{amount} · {into}" if into else amount
            out.append(_flex(f"{title} {amount}", _bubble(title, subtitle, [], None, _t(payload.get("note"), lang), [button])))
        elif kind in ("text", "status"):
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


def _convert(items: list[dict], lang: str) -> list[tuple[int, object]]:
    """One LINE message per bot message, paired with our message id."""
    pairs = []
    for item in items:
        for line_message in to_line_messages([item], lang):
            pairs.append((item["id"], line_message))
    return pairs


# --- Sending ----------------------------------------------------------------
#
# No database transaction is ever open during a call to LINE: sessions are
# opened to read what to send, closed, and opened again to record what was sent.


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
    elif int(row.value) < value:
        row.value = str(value)
    session.flush()


def push_unsent(worker_id: str = DEMO_WORKER_ID) -> int:
    """Push bot messages the LINE user has not received yet, five at a time.

    Used for proactive messages and for results that arrive after a reply was
    already sent (a file that finished processing). Raises if LINE refuses a
    push; nothing is marked as sent in that case, so it is retried later.
    """
    if not config.line_enabled():
        return 0
    with db.session_scope() as session:
        worker = session.get(db.Worker, worker_id)
        if worker is None or not worker.line_user_id:
            return 0
        pointer = session.get(db.Setting, _PUSH_POINTER)
        if pointer is None:
            _set_pointer(session, _last_id(session, worker_id))  # start from now, never replay history
            return 0
        to_user = worker.line_user_id
        pairs = _convert(_new_bot_messages(session, worker_id, int(pointer.value)), worker.language or "th")
    if not pairs:
        return 0

    from linebot.v3.messaging import MessagingApi, PushMessageRequest

    sent = 0
    for start in range(0, len(pairs), MAX_REPLY_MESSAGES):
        chunk = pairs[start : start + MAX_REPLY_MESSAGES]
        with _api_client() as client:
            MessagingApi(client).push_message(PushMessageRequest(to=to_user, messages=[m for _, m in chunk]))
        with db.session_scope() as session:
            _set_pointer(session, chunk[-1][0])
        sent += len(chunk)
    return sent


# --- Receiving --------------------------------------------------------------


def _download(message_id: str) -> bytes:
    from linebot.v3.messaging import MessagingApiBlob

    with _api_client() as client:
        return bytes(MessagingApiBlob(client).get_message_content(message_id=message_id))


def _fetch_content(event) -> Optional[tuple[str, bytes]]:
    """Download an attached file before any database work. Returns (kind, bytes)."""
    from linebot.v3.webhooks import AudioMessageContent, FileMessageContent, ImageMessageContent, MessageEvent

    if not isinstance(event, MessageEvent):
        return None
    content = event.message
    if isinstance(content, AudioMessageContent):
        return "audio", _download(content.id)
    if isinstance(content, (ImageMessageContent, FileMessageContent)):
        return "file", _download(content.id)
    return None


def _handle_event(session: Session, event, worker_id: str, attachment: Optional[tuple[str, bytes]], background: list[str]) -> None:
    from linebot.v3.webhooks import FollowEvent, MessageEvent, PostbackEvent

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
    content = event.message  # typed text never reaches here: see _process_event
    if attachment and attachment[0] == "audio":
        chat.handle_audio(session, data=attachment[1], mime="audio/m4a", worker_id=worker_id)
    elif attachment and attachment[0] == "file":
        # The same checks as an upload through the web page: size and real content type.
        from app.api.evidence import MAX_UPLOAD_BYTES, allowed_mime

        data = attachment[1]
        filename = pipeline.display_filename(getattr(content, "file_name", None) or f"line-{content.id}.jpg")
        mime = allowed_mime(filename, None, data) if 0 < len(data) <= MAX_UPLOAD_BYTES else None
        if mime is None:
            messages.text(
                session,
                "ไฟล์นี้ใช้ไม่ได้ กรุณาส่งไฟล์ PDF, PNG, JPEG, WebP หรือ CSV ขนาดไม่เกิน 10 MB",
                "I cannot use this file. Please send a PDF, PNG, JPEG, WebP or CSV file of at most 10 MB.",
                None,
                worker_id,
            )
            return
        evidence = chat.handle_file(session, filename=filename, data=data, mime=mime, worker_id=worker_id)
        background.append(evidence.id)


def _process_event(event, attachment: Optional[tuple[str, bytes]], background: list[str]) -> Optional[tuple[str, list[tuple[int, object]]]]:
    """Handle one event in its own transaction. Returns (reply_token, messages) to send."""
    event_id = getattr(event, "webhook_event_id", None)
    user_id = getattr(getattr(event, "source", None), "user_id", None)
    with db.session_scope() as session:
        worker = db.ensure_demo_worker(session)
        if event_id:
            key = f"line_event:{event_id}"
            if session.get(db.Setting, key) is not None:
                logger.info("Ignored a LINE event that was delivered twice")
                return None
            session.add(db.Setting(key=key, value="1"))
        if not user_id:
            return None
        if worker.line_user_id is None:
            worker.line_user_id = user_id  # the first LINE user to arrive owns this demo
            messages.log(session, "line_linked", "เชื่อมบัญชี LINE กับผู้ช่วยนี้แล้ว", "Linked a LINE account to this assistant", worker.id)
        elif worker.line_user_id != user_id:
            logger.warning("Ignored a LINE event from a user who is not the owner of this demo")
            return None
        before = _last_id(session, worker.id)
        worker_id, lang = worker.id, worker.language or "th"
        typed = _typed_text(event)
        if typed is None:
            try:
                _handle_event(session, event, worker_id, attachment, background)
            except chat.ChatError as exc:
                _declined(session, exc, worker_id)
            return _reply(session, event, worker_id, lang, before)

    # Typed text goes to the same engine as the web chat, so the model drives LINE
    # too. A model call must never happen inside a transaction, so this runs
    # between them.
    _show_typing(user_id)
    try:
        agent.handle_message(typed, worker_id)
    except chat.ChatError as exc:
        with db.session_scope() as session:
            _declined(session, exc, worker_id)
    with db.session_scope() as session:
        return _reply(session, event, worker_id, lang, before)


def _typed_text(event) -> Optional[str]:
    from linebot.v3.webhooks import MessageEvent, TextMessageContent

    if isinstance(event, MessageEvent) and isinstance(event.message, TextMessageContent):
        return event.message.text
    return None


def _declined(session: Session, exc: "chat.ChatError", worker_id: str) -> None:
    logger.info("LINE event declined: %s", exc.message)
    if exc.status_code != 403:  # for 403 the consent prompt was already posted
        messages.text(session, exc.message, exc.message, None, worker_id)


def _reply(session: Session, event, worker_id: str, lang: str, before: int) -> Optional[tuple[str, list[tuple[int, object]]]]:
    pairs = _convert(_new_bot_messages(session, worker_id, before), lang)
    if session.get(db.Setting, _PUSH_POINTER) is None:
        _set_pointer(session, before)
    reply_token = getattr(event, "reply_token", None)
    return (reply_token, pairs) if reply_token and pairs else None


def _show_typing(user_id: Optional[str]) -> None:
    """LINE's typing dots while the model thinks. Cosmetic: a failure is logged and ignored."""
    if not user_id or not config.llm_enabled():
        return
    try:
        from linebot.v3.messaging import MessagingApi, ShowLoadingAnimationRequest

        with _api_client() as client:
            MessagingApi(client).show_loading_animation(ShowLoadingAnimationRequest(chat_id=user_id, loading_seconds=20))
    except Exception as exc:  # noqa: BLE001 - the reply matters, the dots do not
        logger.warning("Could not show the LINE typing indicator: %s", exc)


def handle_webhook(body: bytes, signature: Optional[str]) -> list[str]:
    """Process one webhook call. Returns evidence ids to process in the background.

    Raises LineError(503) when LINE is not configured and LineError(400) on a bad
    signature. The signature is checked against the raw body before anything else.
    Each event is handled on its own: one failing event is logged and the rest
    still run, so LINE is answered 200 and does not resend events already handled.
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
        try:
            attachment = _fetch_content(event)
            result = _process_event(event, attachment, background)
            if result is None:
                continue
            reply_token, pairs = result
            first = pairs[:MAX_REPLY_MESSAGES]  # a reply carries at most five; the rest are pushed
            with _api_client() as client:
                MessagingApi(client).reply_message(ReplyMessageRequest(reply_token=reply_token, messages=[m for _, m in first]))
            with db.session_scope() as session:
                _set_pointer(session, first[-1][0])
        except Exception:  # noqa: BLE001 - never let one event fail the whole call
            logger.exception("A LINE event could not be handled")
    return background
