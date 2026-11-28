"""API routes beyond the core contract: chat, capture, demo controls, verify, lender, statements."""
import base64
import hashlib
import hmac
import json

import pytest

from lib import config, line_bot


def messages(client, after=0):
    return client.get(f"/api/chat/messages?after={after}").json()["items"]


def agree(client):
    client.get("/api/chat/messages")
    assert client.post("/api/chat/action", json={"action": "consent_agree"}).status_code == 200
    assert client.post("/api/chat/action", json={"action": "contact_yes"}).status_code == 200


def png(name):
    return (config.SYNTHETIC_DIR / name).read_bytes()


# --- Chat -------------------------------------------------------------------


def test_the_bot_speaks_first_with_the_consent_message(client):
    body = client.get("/api/chat/messages").json()
    assert body["worker"] == {"consented": False, "language": "th"}
    (first,) = body["items"]
    assert first["sender"] == "bot" and first["kind"] == "text"
    assert first["payload"]["quick_replies"][0]["action"] == "consent_agree"
    assert client.get("/api/chat/messages").json()["items"] == body["items"]  # not repeated


def test_send_records_income_and_after_cursor_pages(client):
    agree(client)
    last = messages(client)[-1]["id"]
    assert client.post("/api/chat/send", json={"text": "ขายได้ 1,200 วันนี้"}).json() == {"ok": True, "driver": "rules"}
    new = messages(client, after=last)
    assert [m["sender"] for m in new] == ["user", "bot"]
    assert "฿1,200" in new[1]["payload"]["text"]["th"]
    passport = client.get("/api/passport").json()
    assert [(l["amount_thb"], l["tier"]) for l in passport["lines"]] == [(1200, "self_declared")]
    assert passport["integrity"]["passport_id"].startswith("pp_")


def test_chat_errors_use_the_error_shape(client):
    agree(client)
    assert client.post("/api/chat/send", json={"text": ""}).status_code == 422
    response = client.post("/api/chat/action", json={"action": "nope"})
    assert response.status_code == 422 and "error" in response.json()
    response = client.post("/api/actions/act_missing/decide", json={"decision": "yes"})
    assert response.status_code == 404 and "error" in response.json()


def test_upload_before_consent_is_refused(client):
    client.get("/api/chat/messages")
    response = client.post("/api/chat/upload", files={"file": ("ridehail_2026-08.png", png("ridehail_2026-08.png"), "image/png")})
    assert response.status_code == 403
    assert client.get("/api/evidence").json()["items"] == []


def test_files_dropped_in_chat_are_read_matched_and_summarised(client):
    agree(client)
    for name, mime in (
        ("ridehail_2026-08.png", "image/png"),
        ("courier_2026-09_doctored.png", "image/png"),
        ("bank_statement_2026-09.csv", "text/csv"),
    ):
        response = client.post("/api/chat/upload", files={"file": (name, png(name), mime)})
        assert response.status_code == 202, response.text
        assert response.json()["status"] == "processing"

    items = client.get("/api/evidence").json()["items"]
    assert {item["status"] for item in items} == {"done"}
    by_name = {item["filename"]: item for item in items}
    assert by_name["bank_statement_2026-09.csv"]["used_fallback"] is False  # parsed by plain code
    assert by_name["courier_2026-09_doctored.png"]["flags"] == ["possible_edit", "total_mismatch"]

    lines = {l["source"]["document"]: l for l in client.get("/api/passport").json()["lines"]}
    assert lines["ridehail_2026-08.png"]["tier"] == "bank_verified"
    assert lines["courier_2026-09_doctored.png"]["tier"] == "flagged"
    assert lines["courier_2026-09_doctored.png"]["counted"] is False

    chat = messages(client)
    statuses = [m["payload"]["text"]["en"] for m in chat if m["kind"] == "status"]
    assert any("Possible issue detected. Not counted" in s and "not an accusation" in s for s in statuses)
    assert any("Bank-verified" in s for s in statuses) or any("matched to your income" in s for s in statuses)
    assert [m for m in chat if m["kind"] == "file"][0]["payload"]["filename"] == "ridehail_2026-08.png"
    cards = [m for m in chat if m["kind"] == "card"]
    assert cards[-1]["payload"]["title"]["en"] == "Financial Passport updated"
    assert any(b.get("url") == "/review" for b in cards[-1]["payload"]["buttons"])


def test_share_approval_flow_and_lender_alert(client):
    agree(client)
    client.post("/api/chat/send", json={"text": "ขายได้ 900"})
    client.post("/api/chat/action", json={"action": "share_start"})
    approval = [m for m in messages(client) if m["kind"] == "approval"][-1]["payload"]
    assert client.get("/api/share").json()["items"] == []

    response = client.post(f"/api/actions/{approval['action_id']}/decide", json={"decision": "yes"})
    assert response.json() == {"status": "approved"}
    card = [m for m in messages(client) if m["kind"] == "card"][-1]["payload"]
    token = card["copy_text"].rsplit("/", 1)[1]
    assert client.post(f"/api/actions/{approval['action_id']}/decide", json={"decision": "yes"}).status_code == 409

    view = client.get(f"/api/share/{token}")
    assert view.status_code == 200
    assert "file_url" not in json.dumps(view.json())
    assert view.json()["share"]["recipient_name"] == "Lender"
    products = client.get(f"/api/lender/{token}/products").json()
    assert len(products["items"]) == 4 and "not a credit decision" in products["disclaimer"]["en"]
    assert len(client.get("/api/share").json()["items"][0]["access_log"]) == 1  # products did not log a view
    assert client.get("/api/lender/nope/products").status_code == 404

    grant_id = client.get("/api/share").json()["items"][0]["id"]
    client.post(f"/api/share/{grant_id}/revoke")
    assert client.get(f"/api/lender/{token}/products").status_code == 410


# --- Capture and demo controls ----------------------------------------------


def test_simulated_payment_appears_in_chat_and_passport(client):
    assert client.post("/api/dev/simulate-payment", json={"amount_thb": 350}).status_code == 409  # consent first
    agree(client)
    line = client.post("/api/dev/simulate-payment", json={"amount_thb": 350}).json()["line"]
    assert (line["amount_thb"], line["tier"], line["source"]["type"]) == (350, "payment_verified", "promptpay")
    assert [m["payload"]["amount_thb"] for m in messages(client) if m["kind"] == "payment"] == [350]
    assert client.get("/api/passport").json()["summary"]["verified_share"] == 1.0
    assert client.post("/api/dev/simulate-payment", json={"amount_thb": 0}).status_code == 422
    assert client.post("/api/dev/simulate-payment").status_code == 200  # a random small payment


def test_checkin_endpoint(client):
    agree(client)
    line = client.post("/api/checkin", json={"level": "slow"}).json()["line"]
    assert (line["tier"], line["amount_thb"]) == ("confirmed_estimate", 300)
    assert client.post("/api/checkin", json={"level": "meh"}).status_code == 422


def test_seed_loads_the_demo_and_reset_clears_it(client):
    seeded = client.post("/api/dev/seed").json()
    assert seeded["ok"] is True and seeded["evidence"] == 10 and seeded["lines"] > 150
    assert seeded["demo_now"].startswith("2026-11-03T18:30")

    passport = client.get("/api/passport").json()
    summary = passport["summary"]
    assert summary["months_covered"] == 3 and summary["stable_months"] == 3
    assert summary["flagged_count"] == 1 and summary["income_streams"] >= 4
    assert 0.5 < summary["verified_share"] < 0.8
    assert passport["months"][-1] == {**passport["months"][-1], "month": "2026-11", "in_progress": True}
    october, september = passport["months"][2]["counted_thb"], passport["months"][1]["counted_thb"]
    assert october < september  # the slow last week of October shows

    me = client.get("/api/me").json()
    assert me["worker"]["consented_at"] and me["worker"]["contact_consent_at"]
    assert me["llm_enabled"] is False and me["line_enabled"] is False
    assert client.get("/api/dev/clock").json()["quiet_hours"] is False
    assert any(item["kind"] == "demo_seeded" for item in client.get("/api/activity").json()["items"])
    assert 0 < client.get("/api/readiness").json()["percent"] <= 100
    assert {n["type"] for n in client.get("/api/nudges").json()["items"]} >= {"flagged_line", "missing_evidence", "missing_day"}

    assert client.post("/api/dev/reset").json() == {"ok": True}
    assert client.get("/api/passport").json()["lines"] == []
    assert client.get("/api/me").json()["worker"]["consented_at"] is None


def test_demo_clock_jobs_and_nudge_buttons(client):
    client.post("/api/dev/seed")
    before = client.get("/api/dev/clock").json()["now_bkk"]
    assert client.post("/api/dev/run-job", json={"job": "weekly_brief"}).json()["sent"] == 1
    assert client.post("/api/dev/run-job", json={"job": "evening_checkin"}).json()["sent"] == 1
    assert client.post("/api/dev/run-job", json={"job": "dance"}).status_code == 422
    after = client.post("/api/dev/advance-time", json={"days": 1}).json()["now_bkk"]
    assert before[:10] == "2026-11-03" and after[:10] == "2026-11-04"
    assert client.post("/api/dev/advance-time", json={"days": 0}).status_code == 422

    missing = next(n for n in client.get("/api/nudges").json()["items"] if n["item_ref"] == "missing:2026-11-02")
    assert client.post(f"/api/nudges/{missing['id']}/act", json={"action": "same"}).json() == {"status": "acted"}
    lines = client.get("/api/passport").json()["lines"]
    assert any(l["earned_on"] == "2026-11-02" and l["tier"] == "confirmed_estimate" for l in lines)
    assert client.post(f"/api/nudges/{missing['id']}/act", json={"action": "same"}).status_code == 409
    assert client.post("/api/nudges/ng_x/dismiss").status_code == 404

    paused = client.post("/api/contact", json={"consent": False}).json()
    assert paused["contact_consent_at"] is None
    assert client.post("/api/dev/run-job", json={"job": "weekly_brief"}).json() == {"ok": True, "sent": 0, "reason": "no_consent"}
    assert client.post("/api/contact", json={"consent": True, "paused_until": "soon"}).status_code == 422


def test_dev_endpoints_can_be_switched_off(client, monkeypatch):
    monkeypatch.setattr(config, "ALLOW_DEV_ENDPOINTS", False)
    for path in ("/api/dev/seed", "/api/dev/simulate-payment", "/api/dev/advance-time", "/api/dev/tamper/pp_x"):
        response = client.post(path, json={})
        assert response.status_code == 403 and "error" in response.json()


# --- Verify, tamper, statements, APR ----------------------------------------


def test_verify_then_tamper_then_restore(client):
    client.post("/api/dev/seed")
    passport_id = client.get("/api/passport").json()["integrity"]["passport_id"]
    good = client.get(f"/api/verify/{passport_id}").json()
    assert good["valid"] is True and good["tampered_demo"] is False

    change = client.post(f"/api/dev/tamper/{passport_id}").json()
    assert change["field"] == "avg_monthly_income_thb" and change["new"] == change["old"] + 7000
    bad = client.get(f"/api/verify/{passport_id}").json()
    assert bad["valid"] is False
    assert bad["checks"] == {"hash_matches": False, "signature_valid": False}
    assert bad["sha256_signed"] != bad["sha256_recomputed"]

    assert client.post(f"/api/dev/tamper/{passport_id}/restore").json() == {"ok": True}
    assert client.get(f"/api/verify/{passport_id}").json()["valid"] is True
    assert client.get("/api/verify/pp_missing").status_code == 404
    assert client.post(f"/api/dev/tamper/{passport_id}", json={"field": "summary_text"}).status_code == 422


def test_statement_pdf(client):
    client.post("/api/dev/seed")
    items = client.get("/api/statements").json()["items"]
    assert [item["month"] for item in items] == ["2026-11", "2026-10", "2026-09", "2026-08"]
    assert items[0]["in_progress"] is True
    response = client.get("/api/statement/2026-09.pdf")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF") and len(response.content) > 5000
    assert client.get("/api/statement/2025-01.pdf").status_code == 404
    assert client.get("/api/statement/banana.pdf").status_code == 422


def test_apr_endpoints(client):
    default = client.get("/api/apr/default").json()
    assert default["inputs"]["principal_thb"] == 10000 and default["saving_thb"] > 2500
    body = {"principal_thb": 20000, "informal": {"daily_payment_thb": 300, "days": 90}, "regulated": {"apr_pct": 25, "months": 6}}
    result = client.post("/api/apr", json=body).json()
    assert result["informal"]["total_repaid_thb"] == 27000
    assert result["saving_thb"] == 27000 - result["regulated"]["total_repaid_thb"]
    body["principal_thb"] = 0
    assert client.post("/api/apr", json=body).status_code == 422


# --- LINE webhook -----------------------------------------------------------


def _sign(body: bytes, secret: str) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def test_line_webhook_is_off_without_credentials(client):
    for path in ("/api/line/webhook", "/webhook/line"):
        response = client.post(path, content=b"{}", headers={"X-Line-Signature": "x"})
        assert response.status_code == 503 and "error" in response.json()


def test_line_webhook_checks_the_signature_on_the_raw_body(client, monkeypatch):
    monkeypatch.setattr(config, "LINE_CHANNEL_SECRET", "test-secret")
    monkeypatch.setattr(config, "LINE_CHANNEL_ACCESS_TOKEN", "test-token")
    body = b'{"destination":"U0","events":[]}'
    assert client.post("/webhook/line", content=body, headers={"X-Line-Signature": "wrong"}).status_code == 400
    assert client.post("/webhook/line", content=body).status_code == 400
    good = client.post("/webhook/line", content=body, headers={"X-Line-Signature": _sign(body, "test-secret")})
    assert good.status_code == 200 and good.json() == {"ok": True}
    assert not line_bot.verify_signature(body + b" ", _sign(body, "test-secret"), "test-secret")


def test_every_message_kind_converts_to_a_line_message(client):
    client.post("/api/dev/seed")
    client.post("/api/dev/simulate-payment", json={"amount_thb": 120})
    client.post("/api/chat/action", json={"action": "share_start"})
    client.post("/api/chat/action", json={"action": "summary"})
    items = messages(client)
    assert {m["kind"] for m in items} >= {"text", "status", "card", "payment", "approval"}
    for lang in ("th", "en"):
        converted = line_bot.to_line_messages(items, lang)
        assert len(converted) == sum(1 for m in items if m["sender"] == "bot")
        assert {type(m).__name__ for m in converted} == {"TextMessage", "FlexMessage"}


# --- Regressions from code review -------------------------------------------


def test_the_signature_check_never_returns_passport_contents(client):
    client.post("/api/dev/seed")
    token = client.post("/api/share", json={"recipient_name": "Lender", "expires_in_days": 30}).json()["token"]
    passport_id = client.get(f"/api/share/{token}").json()["integrity"]["passport_id"]
    assert len(passport_id) == len("pp_") + 32  # not guessable

    public = client.get(f"/api/verify/{passport_id}").json()
    assert public["valid"] is True and public["payload"] is None and public["payload_included"] is False
    # Even with the token, the check never hands out the contents: those come only
    # from /api/share/{token}, which enforces expiry and logs every view.
    with_token = client.get(f"/api/verify/{passport_id}?token={token}").json()
    assert with_token["valid"] is True and with_token["payload"] is None
    assert len(client.get("/api/share").json()["items"][0]["access_log"]) == 1  # only the real view

    client.post(f"/api/share/{token}/revoke")
    assert client.get(f"/api/share/{token}").status_code == 410  # revoking cuts off the data
    assert client.get(f"/api/verify/{passport_id}?token={token}").json()["payload"] is None


def test_security_headers_are_set(client):
    response = client.get("/healthz")
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_sample_data_fallback_is_demo_only(client, monkeypatch):
    agree(client)
    monkeypatch.setattr(config, "ALLOW_DEV_ENDPOINTS", False)
    name = "ridehail_2026-08.png"
    client.post("/api/chat/upload", files={"file": (name, png(name), "image/png")})
    (item,) = client.get("/api/evidence").json()["items"]
    assert item["status"] == "failed" and item["used_fallback"] is False
    assert client.get("/api/passport").json()["lines"] == []


def test_ten_files_at_once_all_report_back_in_chat(client):
    agree(client)
    names = [p.name for p in sorted(config.SYNTHETIC_DIR.iterdir()) if p.suffix in (".png", ".pdf")]
    assert len(names) == 10
    for name in names:
        assert client.post("/api/chat/upload", files={"file": (name, png(name), "application/octet-stream")}).status_code == 202
    statuses = [m["payload"]["text"]["en"] for m in messages(client) if m["kind"] == "status"]
    for name in names:
        assert any(name in status for status in statuses), name


def test_line_events_only_from_the_first_user_and_never_twice(client, monkeypatch):
    from lib import db

    monkeypatch.setattr(config, "LINE_CHANNEL_SECRET", "test-secret")
    monkeypatch.setattr(config, "LINE_CHANNEL_ACCESS_TOKEN", "test-token")
    replies = []
    monkeypatch.setattr("linebot.v3.messaging.MessagingApi.reply_message", lambda self, request, **kw: replies.append(request))

    def event(user, event_id, text):
        return {
            "type": "message", "mode": "active", "timestamp": 1790000000000, "webhookEventId": event_id,
            "deliveryContext": {"isRedelivery": False}, "replyToken": "token-" + event_id,
            "source": {"type": "user", "userId": user},
            "message": {"type": "text", "id": "1" + event_id[-3:], "quoteToken": "q", "text": text},
        }

    def post(*events):
        body = json.dumps({"destination": "U0", "events": list(events)}).encode()
        return client.post("/webhook/line", content=body, headers={"X-Line-Signature": _sign(body, "test-secret")})

    assert post(event("Uowner", "01HEVENT001", "ตกลง")).status_code == 200
    assert post(event("Uowner", "01HEVENT002", "ขายได้ 500")).status_code == 200
    assert post(event("Uowner", "01HEVENT002", "ขายได้ 500")).status_code == 200  # delivered twice
    assert post(event("Ustranger", "01HEVENT003", "ขายได้ 9999")).status_code == 200  # not the owner
    assert [l["amount_thb"] for l in client.get("/api/passport").json()["lines"]] == [500]
    with db.session_scope() as session:
        assert session.get(db.Worker, "demo-worker-1").line_user_id == "Uowner"
    assert len(replies) == 2 and all(len(r.messages) <= 5 for r in replies)
