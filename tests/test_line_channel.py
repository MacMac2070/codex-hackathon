"""LINE as the channel in and out: typed LINE messages reach the same engine (and
model) as the web chat, every message kind has a LINE form, and a payment is
pushed to LINE as soon as it is recorded."""
import base64
import hashlib
import hmac
import json

import pytest

from lib import agent, config, db, line_bot, messages
from lib.types import DEMO_WORKER_ID


@pytest.fixture()
def line_on(temp_app, monkeypatch):
    monkeypatch.setattr(config, "LINE_CHANNEL_SECRET", "test-secret")
    monkeypatch.setattr(config, "LINE_CHANNEL_ACCESS_TOKEN", "test-token")
    return temp_app


def _text_event(text, event_id="evt-1"):
    body = {
        "destination": "U0",
        "events": [
            {
                "type": "message",
                "mode": "active",
                "timestamp": 1795870000000,
                "webhookEventId": event_id,
                "deliveryContext": {"isRedelivery": False},
                "replyToken": "reply-token",
                "source": {"type": "user", "userId": "U-owner"},
                "message": {"type": "text", "id": "m1", "quoteToken": "q", "text": text},
            }
        ],
    }
    raw = json.dumps(body).encode()
    signature = base64.b64encode(hmac.new(b"test-secret", raw, hashlib.sha256).digest()).decode()
    from linebot.v3 import WebhookParser

    return WebhookParser("test-secret").parse(raw.decode(), signature)[0]


def test_typed_line_text_goes_through_the_same_engine_as_the_web_chat(line_on, monkeypatch):
    seen = []

    def engine(text, worker_id):
        seen.append(text)
        with db.session_scope() as session:
            messages.text(session, "รับทราบ", "Noted", None, worker_id)
        return "model"

    monkeypatch.setattr(agent, "handle_message", engine)
    monkeypatch.setattr(line_bot, "_show_typing", lambda user_id: None)

    result = line_bot._process_event(_text_event("sold 2,000 and spent 500"), None, [])
    assert seen == ["sold 2,000 and spent 500"]
    reply_token, pairs = result
    assert reply_token == "reply-token"
    assert [type(m).__name__ for _, m in pairs] == ["TextMessage"]
    with db.session_scope() as session:
        assert session.get(db.Worker, DEMO_WORKER_ID).line_user_id == "U-owner"

    # LINE sometimes delivers an event twice: the engine is not asked again.
    assert line_bot._process_event(_text_event("sold 2,000 and spent 500"), None, []) is None
    assert len(seen) == 1


def test_a_qr_payment_card_has_a_line_form_and_ai_lines_are_left_out():
    items = [
        {"id": 1, "sender": "bot", "kind": "status", "payload": {"text": {"th": "AI เลือก", "en": "AI chose"}, "state": "ai"}},
        {
            "id": 2,
            "sender": "bot",
            "kind": "payment_request",
            "payload": {"charge_id": "chrg_1", "amount_thb": 120, "title": {"th": "สแกนจ่าย", "en": "Scan to pay"}, "note": {"th": "จำลอง", "en": "Simulated"}},
        },
    ]
    for lang in ("th", "en"):
        converted = line_bot.to_line_messages(items, lang)
        assert [type(m).__name__ for m in converted] == ["FlexMessage"]
        bubble = json.dumps(converted[0].contents.to_dict(), ensure_ascii=False)
        assert "฿120" in bubble and "/pay/chrg_1" in bubble


def test_a_recorded_payment_is_pushed_to_line_at_once(line_on, client, monkeypatch):
    pushed = []
    monkeypatch.setattr(line_bot, "push_unsent", lambda worker_id=DEMO_WORKER_ID: pushed.append(worker_id) or 1)
    client.get("/api/chat/messages")
    client.post("/api/chat/action", json={"action": "consent_agree"})
    paid = client.post("/api/gateway/stall/pay", json={"amount_thb": 80})
    assert paid.status_code == 200, paid.text
    assert pushed == [DEMO_WORKER_ID]


def test_a_failed_line_push_does_not_undo_the_payment(line_on, client, monkeypatch):
    def broken(worker_id=DEMO_WORKER_ID):
        raise RuntimeError("LINE is down")

    monkeypatch.setattr(line_bot, "push_unsent", broken)
    client.get("/api/chat/messages")
    client.post("/api/chat/action", json={"action": "consent_agree"})
    assert client.post("/api/gateway/stall/pay", json={"amount_thb": 80}).status_code == 200
    with db.session_scope() as session:
        assert [line.amount_thb for line in session.query(db.IncomeLine).filter_by(source_type="promptpay")] == [80]


def test_the_line_stand_in_page_uses_the_same_chat(client):
    page = client.get("/line?lang=en")
    assert page.status_code == 200
    html = page.text
    assert "js/chat.js" in html and "js/line.js" in html and "css/line.css" in html
    for element in ('id="thread"', 'id="composer"', 'id="demo-toggle"', 'id="richmenu"'):
        assert element in html
    assert "simulated" in html.lower()
