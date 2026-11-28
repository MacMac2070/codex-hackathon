"""The simulated payment gateway and our webhook: a paid QR records income by itself."""
import json
from datetime import datetime

import pytest
from sqlalchemy import inspect

from app.api import payments as payments_api
from lib import chat, clock, config, db, gateway, gateway_log, parser, payments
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
        assert error.value.status_code == 401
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

    assert client.post("/webhook/payment", content=body).status_code == 401
    wrong = client.post("/webhook/payment", content=body, headers={"X-Gateway-Signature": "0" * 64})
    assert wrong.status_code == 401 and "error" in wrong.json()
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
    assert client.post("/webhook/payment", content=b"{}").status_code == 401


def test_reset_clears_charges(client):
    agree(client)
    charge = client.post("/api/payments/request", json={"amount_thb": 60}).json()
    client.post("/api/dev/reset")
    assert client.get(f"/api/gateway/charges/{charge['id']}").status_code == 404


# --- The stall's standing QR, the step log and the stage controls -------------


def passport_lines(client):
    return client.get("/api/passport").json()["lines"]


def steps(client, query=""):
    return client.get(f"/api/gateway/events{query}").json()["items"]


def kinds(client, query=""):
    return [step["kind"] for step in steps(client, query)]


@pytest.fixture()
def quick_lunch(monkeypatch):
    """Run the busy lunch with no pauses, and wait for it to finish."""
    monkeypatch.setattr(payments_api, "BUSY_LUNCH_GAP_SECONDS", 0)

    def finish():
        payments_api._busy_thread.join(timeout=20)
        assert not payments_api._busy_thread.is_alive()

    return finish


def test_paying_the_stall_qr_records_exactly_one_payment_verified_line(client):
    stall = client.get("/api/gateway/stall").json()
    assert stall["accepting"] is False and stall["simulated"] is True
    assert stall["pay_url"] == f"{config.BASE_URL}/stall" and stall["max_amount_thb"] == gateway.MAX_CHARGE_THB
    assert client.post("/api/gateway/stall/pay", json={"amount_thb": 80}).status_code == 409  # consent first
    assert steps(client) == []  # a refused payment leaves no charge behind

    agree(client)
    assert client.get("/api/gateway/stall").json()["accepting"] is True
    before = len(client.get("/api/chat/messages").json()["items"])
    paid = client.post("/api/gateway/stall/pay", json={"amount_thb": 80, "payer_name": "Khun Ploy"}).json()
    assert (paid["status"], paid["amount_thb"]) == ("successful", 80)

    (line,) = passport_lines(client)
    assert (line["amount_thb"], line["tier"], line["id"]) == (80, "payment_verified", paid["line_id"])
    assert line["source"]["line_ref"] == paid["charge_id"]
    # The owner did nothing: no payment request was shown, only the "payment received" bubble.
    new = client.get("/api/chat/messages").json()["items"][before:]
    assert [m["kind"] for m in new] == ["payment"]
    assert new[0]["payload"]["amount_thb"] == 80 and new[0]["payload"]["payer"] == "Khun Ploy"
    assert client.get(f"/api/gateway/charges/{paid['charge_id']}").json()["status"] == "successful"


def test_the_stall_pages_and_its_qr(client):
    assert client.get("/stall").status_code == 200
    stage = client.get("/gateway?lang=en")
    assert stage.status_code == 200
    assert 'src="/stall"' in stage.text and 'src="/chat"' in stage.text  # the two phones
    assert "Payment gateway (simulated)" in stage.text
    assert "x-frame-options" not in stage.headers  # nothing stops the same-origin frames
    assert 'href="/gateway"' in client.get("/more").text
    qr = client.get("/api/gateway/stall/qr.svg")
    assert qr.status_code == 200 and qr.headers["content-type"].startswith("image/svg+xml") and b"<svg" in qr.content


@pytest.mark.parametrize("amount", [0, -5, 100_001, 12.5, "abc", None])
def test_the_stall_refuses_amounts_outside_the_charge_limits(client, amount):
    agree(client)
    assert client.post("/api/gateway/stall/pay", json={"amount_thb": amount}).status_code == 422
    assert client.post("/api/gateway/stall/pay", json={}).status_code == 422
    assert passport_lines(client) == [] and steps(client) == []


def test_steps_are_listed_in_the_order_they_happened(client):
    agree(client)
    paid = client.post("/api/gateway/stall/pay", json={"amount_thb": 120, "payer_name": "Khun Nat"}).json()
    log = steps(client)
    assert [step["kind"] for step in log] == [
        "charge_created",
        "charge_paid",
        "webhook_sent",
        "signature_verified",
        "income_recorded",
    ]
    assert [step["actor"] for step in log] == ["gateway", "customer", "gateway", "app", "app"]
    ids = [step["id"] for step in log]
    assert ids == sorted(ids) and len(set(ids)) == 5
    assert all(step["charge_id"] == paid["charge_id"] and step["amount_thb"] == 120 for step in log)
    created, charge_paid, sent, verified, recorded = log
    assert created["detail"] == {"via": "stall_qr"} and charge_paid["detail"] == {"payer_name": "Khun Nat"}
    assert recorded["detail"] == {"line_id": paid["line_id"], "tier": "payment_verified"}
    # The signature is shown shortened, never in full.
    with db.session_scope() as session:
        full = gateway.sign(gateway.encode_event(gateway.build_event(gateway.confirm(session, paid["charge_id"]))))
    assert sent["detail"]["signature"] == f"{full[:8]}…{full[-4:]}" == verified["detail"]["signature"]
    assert full not in json.dumps(log)

    # `after` returns only what came later; without it the most recent steps come back.
    assert kinds(client, f"?after={ids[2]}") == ["signature_verified", "income_recorded"]
    assert steps(client, f"?after={ids[-1]}") == []
    assert kinds(client, "?limit=2") == ["signature_verified", "income_recorded"]
    assert kinds(client, "?after=0&limit=2") == ["charge_created", "charge_paid"]
    assert client.get("/api/gateway/events?after=-1").status_code == 422
    feed = client.get("/api/gateway/events").json()
    assert (feed["oldest_id"], feed["latest_id"]) == (ids[0], ids[-1])
    assert feed["summary"] == {"recorded": 1, "recorded_thb": 120, "duplicates_ignored": 0, "rejected": 0}


def test_a_qr_the_owner_asked_for_is_logged_too(client):
    agree(client)
    charge = client.post("/api/payments/request", json={"amount_thb": 350}).json()
    assert steps(client)[0]["detail"] == {"via": "owner_request"}
    client.post(f"/api/gateway/charges/{charge['id']}/pay", json={"payer_name": "Khun Mai"})
    assert kinds(client) == ["charge_created", "charge_paid", "webhook_sent", "signature_verified", "income_recorded"]
    client.post(f"/api/gateway/charges/{charge['id']}/pay")  # paying again only resends the notification
    assert kinds(client)[5:] == ["webhook_sent", "signature_verified", "duplicate_ignored"]


def test_sending_the_same_webhook_again_records_nothing_new(client):
    agree(client)
    assert client.post("/api/gateway/demo/replay").status_code == 409  # nothing has been paid yet
    paid = client.post("/api/gateway/stall/pay", json={"amount_thb": 60}).json()
    seen = len(steps(client))

    again = client.post("/api/gateway/demo/replay")
    assert again.status_code == 200
    assert again.json() == {"charge_id": paid["charge_id"], "amount_thb": 60, "duplicate": True, "line_id": paid["line_id"]}
    assert client.post("/api/gateway/demo/replay", json={"charge_id": paid["charge_id"]}).json()["duplicate"] is True
    assert client.post("/api/gateway/demo/replay", json={"charge_id": "chrg_missing"}).status_code == 409

    assert len(passport_lines(client)) == 1
    assert [m["kind"] for m in client.get("/api/chat/messages").json()["items"]].count("payment") == 1
    later = steps(client)[seen:]
    assert [step["kind"] for step in later] == ["webhook_sent", "signature_verified", "duplicate_ignored"] * 2
    assert later[0]["detail"]["resend"] is True and later[2]["detail"] == {"line_id": paid["line_id"]}
    assert client.get("/api/gateway/events").json()["summary"]["duplicates_ignored"] == 2


def test_a_forged_webhook_gets_401_and_records_nothing(client):
    agree(client)
    client.post("/api/gateway/stall/pay", json={"amount_thb": 45})
    seen = len(steps(client))

    forged = client.post("/api/gateway/demo/forge")
    assert forged.status_code == 200
    answer = forged.json()
    assert (answer["status_code"], answer["recorded"], answer["amount_thb"]) == (401, False, gateway.FORGED_AMOUNT_THB)
    assert [line["amount_thb"] for line in passport_lines(client)] == [45]
    with db.session_scope() as session:
        assert gateway.confirm(session, answer["charge_id"]) is None  # the gateway never made this charge

    sent, rejected = steps(client)[seen:]
    assert (sent["kind"], sent["actor"], sent["detail"]["forged"]) == ("webhook_sent", "outsider", True)
    assert (rejected["kind"], rejected["actor"]) == ("signature_rejected", "app")
    assert rejected["detail"] == {"signature": answer["signature"], "status_code": 401}
    assert rejected["amount_thb"] == gateway.FORGED_AMOUNT_THB  # kept as a claim, never acted on
    assert client.get("/api/gateway/events").json()["summary"]["rejected"] == 1

    # The same happens to anyone who posts to the webhook directly with a bad signature.
    body = gateway.encode_event({"type": "charge.complete", "data": {"charge_id": "chrg_x", "amount_thb": 9}})
    direct = client.post("/webhook/payment", content=body, headers={"X-Gateway-Signature": "f" * 64})
    assert direct.status_code == 401 and direct.json() == {"error": "Invalid webhook signature."}
    assert steps(client)[-1]["detail"] == {"signature": "ffffffff…ffff", "status_code": 401}
    assert len(passport_lines(client)) == 1


def test_a_signed_notification_that_fails_the_checks_is_logged_as_refused(client):
    agree(client)
    charge = client.post("/api/payments/request", json={"amount_thb": 350}).json()
    unpaid = gateway.encode_event({"type": "charge.complete", "data": {"charge_id": charge["id"], "amount_thb": 350}})
    refused = client.post("/webhook/payment", content=unpaid, headers={"X-Gateway-Signature": gateway.sign(unpaid)})
    assert refused.status_code == 409
    last = steps(client)[-1]
    assert (last["kind"], last["charge_id"], last["detail"]["status_code"]) == ("notification_refused", charge["id"], 409)
    assert passport_lines(client) == []


def test_a_rejected_signature_is_stored_cut_down_to_plain_characters():
    assert gateway_log.short_signature(None) == "" and gateway_log.short_signature("  deadbeef ") == "deadbeef"
    hostile = gateway_log.short_signature("<script>alert(1)</script>" * 20)
    assert hostile.startswith("scriptal…") and len(hostile) == 13 and hostile.replace("…", "").isalnum()
    assert gateway_log.short_signature("ab" * 32) == "abababab…abab"


def test_busy_lunch_pays_five_times_with_nothing_tapped(client, quick_lunch):
    assert client.post("/api/gateway/demo/busy-lunch").status_code == 409  # consent first
    agree(client)
    started = client.post("/api/gateway/demo/busy-lunch")
    assert started.status_code == 200
    plan = started.json()
    assert (plan["count"], plan["total_thb"]) == (5, sum(plan["amounts_thb"])) and len(set(plan["amounts_thb"])) > 1
    quick_lunch()

    recorded = passport_lines(client)
    assert sorted(line["amount_thb"] for line in recorded) == sorted(plan["amounts_thb"])
    assert {line["tier"] for line in recorded} == {"payment_verified"}
    assert kinds(client).count("income_recorded") == 5
    feed = client.get("/api/gateway/events").json()
    assert (feed["summary"]["recorded"], feed["summary"]["recorded_thb"]) == (5, plan["total_thb"])
    assert not [m for m in client.get("/api/chat/messages").json()["items"] if m["kind"] == "payment_request"]


def test_only_one_busy_lunch_at_a_time(client):
    agree(client)
    assert payments_api._busy_lock.acquire(blocking=False)  # as if a lunch were under way
    try:
        assert client.post("/api/gateway/demo/busy-lunch").status_code == 409
    finally:
        payments_api._busy_lock.release()
    assert passport_lines(client) == []


def test_stall_log_and_stage_controls_are_demo_only(client, monkeypatch):
    agree(client)
    client.post("/api/gateway/stall/pay", json={"amount_thb": 60})
    seen = len(steps(client))

    monkeypatch.setattr(config, "ALLOW_DEV_ENDPOINTS", False)
    assert client.post("/api/gateway/demo/replay").status_code == 403
    assert client.post("/api/gateway/demo/forge").status_code == 403
    assert client.post("/api/gateway/demo/busy-lunch").status_code == 403
    assert client.post("/api/gateway/stall/pay", json={"amount_thb": 60}).status_code == 403
    assert client.get("/api/gateway/stall").status_code == 403
    assert client.get("/api/gateway/stall/qr.svg").status_code == 403
    assert client.get("/api/gateway/events").status_code == 403
    assert client.post("/api/gateway/demo/forge").json() == {"error": "Demo controls are switched off on this server."}

    monkeypatch.setattr(config, "ALLOW_DEV_ENDPOINTS", True)
    assert len(steps(client)) == seen and len(passport_lines(client)) == 1  # the refused calls did nothing


def test_reset_clears_the_step_log_and_later_steps_get_new_ids(client):
    agree(client)
    client.post("/api/gateway/stall/pay", json={"amount_thb": 60})
    last = steps(client)[-1]["id"]
    client.post("/api/dev/reset")
    feed = client.get("/api/gateway/events").json()
    assert feed["items"] == [] and feed["oldest_id"] is None and feed["summary"]["recorded"] == 0
    agree(client)
    client.post("/api/gateway/stall/pay", json={"amount_thb": 40})
    # Ids are never reused, so a page polling "after=<last id>" still sees the new steps.
    assert len(steps(client, f"?after={last}")) == 5


def test_a_database_from_before_the_step_log_keeps_working(client):
    """An older database has no gateway_event table: starting the app adds it and touches nothing else."""
    agree(client)
    client.post("/api/gateway/stall/pay", json={"amount_thb": 60})
    db.GatewayEvent.__table__.drop(db.engine())
    assert "gateway_event" not in inspect(db.engine()).get_table_names()

    db.init_db()
    assert "gateway_event" in inspect(db.engine()).get_table_names()
    assert [line["amount_thb"] for line in passport_lines(client)] == [60]  # earlier data is untouched
    assert steps(client) == []
    client.post("/api/gateway/stall/pay", json={"amount_thb": 40})
    assert kinds(client)[-1] == "income_recorded" and len(passport_lines(client)) == 2


def test_a_log_that_cannot_be_written_never_changes_the_outcome(agreed, monkeypatch, caplog):
    """The step log is for display: when it fails, a forgery is still refused and a payment still recorded."""
    _details, event = paid_charge(agreed)
    body, _signature = signed(event)

    def broken(*_args, **_kwargs):
        raise RuntimeError("log unavailable")

    monkeypatch.setattr(gateway_log, "_add", broken)
    with pytest.raises(payments.PaymentError) as error:
        payments.handle_webhook(body, "0" * 64)
    assert error.value.status_code == 401
    assert "Could not write the signature_rejected step" in caplog.text  # reported, not hidden
    assert lines(agreed) == []

    result = deliver(agreed, event)  # a genuine notification still gets through and is recorded
    assert result["ok"] is True and "duplicate" not in result
    for kind in ("webhook_sent", "signature_verified", "income_recorded"):
        assert f"Could not write the {kind} step" in caplog.text
    (line,) = lines(agreed)
    assert (line.amount_thb, line.tier) == (350, "payment_verified")
    assert agreed.query(db.GatewayEvent).filter(db.GatewayEvent.kind != "charge_created").count() == 1  # only "charge_paid"

    with pytest.raises(ValueError):
        gateway_log.record(agreed, "no_such_step")  # a wrong step name is a bug, and is raised
