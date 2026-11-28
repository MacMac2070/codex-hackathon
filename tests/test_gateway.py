"""The simulated payment gateway and our webhook: a paid QR records income by itself."""
import json
from datetime import datetime

import pytest

from lib import chat, clock, config, db, gateway, parser, payments
from lib.types import DEMO_WORKER_ID

EVENING = datetime(2026, 11, 3, 18, 30, tzinfo=clock.BANGKOK)


@pytest.fixture()
def agreed(session):
    clock.set_now(session, EVENING)
    chat.handle_action(session, "consent_agree")
    chat.handle_action(session, "contact_yes")
    session.commit()
    return session


def lines(session):
    session.expire_all()
    return session.query(db.IncomeLine).filter_by(worker_id=DEMO_WORKER_ID).all()


def signed(event):
    body = gateway.encode_event(event)
    return body, gateway.sign(body)


def deliver(session, event):
    """Send the notification the way the gateway does: with no transaction of ours open."""
    session.commit()
    return gateway.deliver(event)


def paid_charge(session, amount=350, payer="Khun Ploy"):
    details = payments.request_payment(session, amount)
    event = gateway.pay(session, details["id"], payer)
    session.commit()  # the gateway's side is committed before it notifies anyone
    return details, event


# --- The whole loop ----------------------------------------------------------


def test_paid_qr_records_payment_verified_income_with_no_typing(agreed):
    details, event = paid_charge(agreed)
    assert details["status"] == "pending" and details["simulated"] is True
    assert details["pay_url"] == f"{config.BASE_URL}/pay/{details['id']}"
    assert lines(agreed) == []  # nothing is recorded until the gateway says so

    result = deliver(agreed, event)
    assert result["ok"] is True
    (line,) = lines(agreed)
    assert (line.amount_thb, line.tier, line.counted, line.source_type) == (350, "payment_verified", True, "promptpay")
    assert line.line_ref == details["id"]  # the charge is the line's source reference
    assert line.earned_on == "2026-11-03"
    assert "payment gateway (simulated)" in line.raw_text and "Khun Ploy" in line.raw_text

    kinds = [m.kind for m in agreed.query(db.ChatMessage).order_by(db.ChatMessage.id)]
    assert kinds[-2:] == ["payment_request", "payment"]
    request, bubble = agreed.query(db.ChatMessage).order_by(db.ChatMessage.id).all()[-2:]
    assert request.payload["status"] == "paid"
    assert bubble.payload["amount_thb"] == 350 and "gateway (simulated)" in bubble.payload["source"]["en"]


def test_the_same_notification_twice_is_recorded_once(agreed):
    _details, event = paid_charge(agreed)
    first = deliver(agreed, event)
    second = deliver(agreed, event)
    third = deliver(agreed, gateway.pay(agreed, event["data"]["charge_id"]))  # paying again only resends
    assert second == {"ok": True, "duplicate": True, "line_id": first["line_id"]}
    assert third["duplicate"] is True
    assert len(lines(agreed)) == 1
    assert agreed.query(db.ChatMessage).filter_by(kind="payment").count() == 1


# --- The webhook does not trust what it is sent -------------------------------


def test_a_bad_or_missing_signature_is_rejected(agreed):
    _details, event = paid_charge(agreed)
    body, signature = signed(event)
    for bad in (None, "", "deadbeef", signature[:-1] + ("0" if signature[-1] != "0" else "1")):
        with pytest.raises(payments.PaymentError) as error:
            payments.handle_webhook(body, bad)
        assert error.value.status_code == 400
    with pytest.raises(payments.PaymentError):
        payments.handle_webhook(body + b" ", signature)  # the signature covers the raw body
    assert lines(agreed) == []


def test_a_validly_signed_but_untrue_notification_is_rejected(agreed):
    details = payments.request_payment(agreed, 350)
    agreed.commit()
    unpaid = {"id": "evt_x", "type": "charge.complete", "data": {"charge_id": details["id"], "amount_thb": 350}}
    with pytest.raises(payments.PaymentError) as error:
        payments.handle_webhook(*signed(unpaid))  # the gateway does not show it as paid
    assert error.value.status_code == 409

    event = gateway.pay(agreed, details["id"])
    agreed.commit()
    inflated = json.loads(json.dumps(event))
    inflated["data"]["amount_thb"] = 35000
    with pytest.raises(payments.PaymentError) as error:
        payments.handle_webhook(*signed(inflated))  # the amount must match the charge
    assert error.value.status_code == 409

    unknown = {"id": "evt_y", "type": "charge.complete", "data": {"charge_id": "chrg_nope", "amount_thb": 350}}
    with pytest.raises(payments.PaymentError) as error:
        payments.handle_webhook(*signed(unknown))
    assert error.value.status_code == 404
    assert lines(agreed) == []


def test_malformed_and_unrelated_events(agreed):
    with pytest.raises(payments.PaymentError) as error:
        payments.handle_webhook(b"not json", gateway.sign(b"not json"))
    assert error.value.status_code == 400
    with pytest.raises(payments.PaymentError):
        payments.handle_webhook(*signed({"type": "charge.complete"}))
    assert payments.handle_webhook(*signed({"type": "charge.created", "data": {"charge_id": "x", "amount_thb": 1}})) == {
        "ok": True,
        "ignored": "charge.created",
    }


# --- Charges -----------------------------------------------------------------


def test_an_expired_charge_cannot_be_paid(agreed):
    details = payments.request_payment(agreed, 120)
    clock.advance(agreed, hours=1)
    assert gateway.charge_to_dict(agreed, gateway.get_charge(agreed, details["id"]))["status"] == "expired"
    with pytest.raises(gateway.GatewayError) as error:
        gateway.pay(agreed, details["id"])
    assert error.value.status_code == 410


@pytest.mark.parametrize("amount", [0, -5, 100_001, 12.5, "350", True, None])
def test_bad_amounts_are_refused(agreed, amount):
    with pytest.raises(payments.PaymentError) as error:
        payments.request_payment(agreed, amount)
    assert error.value.status_code == 422


def test_no_payment_requests_before_consent(session):
    with pytest.raises(payments.PaymentError) as error:
        payments.request_payment(session, 100)
    assert error.value.status_code == 409


def test_qr_is_an_svg_of_the_pay_link(agreed):
    details = payments.request_payment(agreed, 80)
    svg = gateway.qr_svg(details["id"])
    assert svg.lstrip().startswith(b"<?xml") or svg.lstrip().startswith(b"<svg")
    assert b"<svg" in svg and len(svg) > 500


def test_the_webhook_secret_is_created_once_and_kept_private(agreed, temp_app):
    first = gateway.webhook_secret()
    gateway._secret_cache.clear()
    assert gateway.webhook_secret() == first and len(first) == 64
    assert oct((temp_app / "keys" / "gateway_webhook_secret").stat().st_mode & 0o777) == "0o600"


# --- Chat --------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, intent, amount",
    [
        ("เก็บเงิน 350", "charge", 350),
        ("qr 120", "charge", 120),
        ("take payment 80", "charge", 80),
        ("รับชำระ ๒๐๐ บาท", "charge", 200),
        ("เก็บเงิน", "charge", None),
        ("got 300 by qr", "income", 300),  # a report of a sale, not a request
        ("ขายได้ 500 สแกนคิวอาร์", "income", 500),
    ],
)
def test_parser_tells_a_payment_request_from_a_sale(text, intent, amount):
    parsed = parser.parse_message(text, EVENING.date())
    assert (parsed.intent, parsed.amount_thb) == (intent, amount)


def test_take_payment_from_chat_with_one_tap_amounts(agreed):
    chat.handle_action(agreed, "charge_start")
    ask = agreed.query(db.ChatMessage).order_by(db.ChatMessage.id.desc()).first()
    assert [r["action"] for r in ask.payload["quick_replies"]] == [f"charge:{a}" for a in chat.CHARGE_PRESETS]
    chat.handle_action(agreed, "charge:120")
    request = agreed.query(db.ChatMessage).filter_by(kind="payment_request").one()
    assert request.payload["amount_thb"] == 120 and request.payload["status"] == "waiting"
    assert lines(agreed) == []


def test_a_typed_number_after_take_payment_is_the_amount_not_a_sale(agreed):
    chat.handle_action(agreed, "charge_start")
    chat.handle_text(agreed, "275")
    assert agreed.query(db.ChatMessage).filter_by(kind="payment_request").one().payload["amount_thb"] == 275
    assert lines(agreed) == []
    chat.handle_text(agreed, "275")  # the question was answered: back to normal handling
    assert agreed.query(db.ChatMessage).filter_by(kind="payment_request").count() == 1


def test_typed_request_and_bad_actions(agreed):
    chat.handle_text(agreed, "เก็บเงิน 350")
    assert agreed.query(db.ChatMessage).filter_by(kind="payment_request").one().payload["amount_thb"] == 350
    for action in ("charge:abc", "charge:0", "charge:999999999"):
        with pytest.raises(chat.ChatError) as error:
            chat.handle_action(agreed, action)
        assert error.value.status_code == 422


# --- API ---------------------------------------------------------------------


def agree(client):
    client.get("/api/chat/messages")
    client.post("/api/chat/action", json={"action": "consent_agree"})
    client.post("/api/chat/action", json={"action": "contact_yes"})


def test_api_flow_from_request_to_recorded_income(client):
    assert client.post("/api/payments/request", json={"amount_thb": 350}).status_code == 409  # consent first
    agree(client)
    charge = client.post("/api/payments/request", json={"amount_thb": 350}).json()
    assert client.get(f"/api/gateway/charges/{charge['id']}").json()["status"] == "pending"
    qr = client.get(charge["qr_url"])
    assert qr.status_code == 200 and qr.headers["content-type"].startswith("image/svg+xml")
    assert client.get(f"/pay/{charge['id']}").status_code == 200

    paid = client.post(f"/api/gateway/charges/{charge['id']}/pay", json={"payer_name": "Khun Nat"})
    assert paid.json() == {"status": "successful", "charge_id": charge["id"]}
    assert client.get(f"/api/gateway/charges/{charge['id']}").json()["status"] == "successful"

    passport = client.get("/api/passport").json()
    (line,) = passport["lines"]
    assert (line["amount_thb"], line["tier"], line["source"]["line_ref"]) == (350, "payment_verified", charge["id"])
    assert passport["summary"]["verified_share"] == 1.0
    messages = client.get("/api/chat/messages").json()["items"]
    assert [m["kind"] for m in messages][-2:] == ["payment_request", "payment"]
    assert messages[-2]["payload"]["status"] == "paid"

    assert client.post(f"/api/gateway/charges/{charge['id']}/pay").status_code == 200  # resend, no double count
    assert len(client.get("/api/passport").json()["lines"]) == 1


def test_webhook_endpoint_checks_the_signature_on_the_raw_body(client):
    agree(client)
    charge = client.post("/api/payments/request", json={"amount_thb": 90}).json()
    with db.session_scope() as session:
        event = gateway.pay(session, charge["id"], "Khun Mai")
    body, signature = signed(event)

    assert client.post("/webhook/payment", content=body).status_code == 400
    wrong = client.post("/webhook/payment", content=body, headers={"X-Gateway-Signature": "0" * 64})
    assert wrong.status_code == 400 and "error" in wrong.json()
    assert client.get("/api/passport").json()["lines"] == []

    good = client.post("/webhook/payment", content=body, headers={"X-Gateway-Signature": signature})
    assert good.status_code == 200 and good.json()["ok"] is True
    assert [l["amount_thb"] for l in client.get("/api/passport").json()["lines"]] == [90]


def test_api_errors_and_demo_switch(client, monkeypatch):
    agree(client)
    assert client.post("/api/payments/request", json={"amount_thb": 0}).status_code == 422
    assert client.get("/api/gateway/charges/chrg_missing").status_code == 404
    assert client.post("/api/gateway/charges/chrg_missing/pay").status_code == 404
    charge = client.post("/api/payments/request", json={"amount_thb": 60}).json()

    monkeypatch.setattr(config, "ALLOW_DEV_ENDPOINTS", False)  # the simulated gateway is demo-only
    assert client.post(f"/api/gateway/charges/{charge['id']}/pay").status_code == 403
    assert client.get(f"/api/gateway/charges/{charge['id']}").status_code == 403
    # The real webhook stays on, and still refuses anything unsigned.
    assert client.post("/webhook/payment", content=b"{}").status_code == 400


def test_reset_clears_charges(client):
    agree(client)
    charge = client.post("/api/payments/request", json={"amount_thb": 60}).json()
    client.post("/api/dev/reset")
    assert client.get(f"/api/gateway/charges/{charge['id']}").status_code == 404
