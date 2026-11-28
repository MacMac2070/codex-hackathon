"""The chat front door: consent, recording income, cards and approval-only sharing."""
from datetime import datetime, timedelta

import pytest

from lib import chat, clock, config, db
from lib.types import DEMO_WORKER_ID

EVENING = datetime(2026, 11, 3, 18, 30, tzinfo=clock.BANGKOK)


@pytest.fixture()
def s(session):
    clock.set_now(session, EVENING)
    return session


@pytest.fixture()
def agreed(s):
    chat.handle_action(s, "consent_agree")
    chat.handle_action(s, "contact_yes")
    return s


def bot_messages(session, kind=None):
    query = session.query(db.ChatMessage).filter_by(sender="bot")
    if kind:
        query = query.filter_by(kind=kind)
    return query.order_by(db.ChatMessage.id).all()


def lines(session):
    return session.query(db.IncomeLine).filter_by(worker_id=DEMO_WORKER_ID).all()


# --- Consent ----------------------------------------------------------------


def test_nothing_is_recorded_before_consent(s):
    chat.handle_text(s, "ขายได้ 1,200 วันนี้")
    assert lines(s) == []
    last = bot_messages(s)[-1]
    assert [r["action"] for r in last.payload["quick_replies"]] == ["consent_agree"]
    assert "consent" in last.payload["text"]["en"].lower()


def test_files_are_refused_before_consent(s):
    with pytest.raises(chat.ChatError) as error:
        chat.handle_file(s, filename="ridehail_2026-08.png", data=b"\x89PNG\r\n\x1a\n", mime="image/png")
    assert error.value.status_code == 403
    assert s.query(db.Evidence).count() == 0


def test_consent_then_contact_permission(s):
    chat.handle_action(s, "consent_agree")
    worker = s.get(db.Worker, DEMO_WORKER_ID)
    assert worker.consented_at and not worker.contact_consent_at
    assert [r["action"] for r in bot_messages(s)[-1].payload["quick_replies"]] == ["contact_yes", "contact_no"]
    chat.handle_action(s, "contact_yes")
    assert s.get(db.Worker, DEMO_WORKER_ID).contact_consent_at


def test_typing_agree_also_gives_consent(s):
    chat.handle_text(s, "ตกลง")
    assert s.get(db.Worker, DEMO_WORKER_ID).consented_at


# --- Recording income -------------------------------------------------------


def test_thai_sentence_records_a_self_declared_line(agreed):
    chat.handle_text(agreed, "ขายได้ 1,200 วันนี้")
    (line,) = lines(agreed)
    assert (line.amount_thb, line.earned_on, line.tier, line.label) == (1200, "2026-11-03", "self_declared", "Cash sales")
    assert line.raw_text == "ขายได้ 1,200 วันนี้"
    reply = bot_messages(agreed)[-1].payload
    assert "฿1,200" in reply["text"]["en"] and "self-declared" in reply["text"]["en"]
    assert reply["quick_replies"][0]["action"] == f"undo:{line.id}"


def test_english_sentence_with_yesterday(agreed):
    chat.handle_text(agreed, "sold 800 yesterday")
    (line,) = lines(agreed)
    assert (line.amount_thb, line.earned_on) == (800, "2026-11-02")


def test_bare_number_is_confirmed_before_recording(agreed):
    chat.handle_text(agreed, "450")
    assert lines(agreed) == []
    replies = bot_messages(agreed)[-1].payload["quick_replies"]
    assert replies[0]["action"] == "income_confirm:450:2026-11-03:cash"
    chat.handle_action(agreed, replies[0]["action"])
    assert [line.amount_thb for line in lines(agreed)] == [450]


def test_undo_removes_the_line(agreed):
    chat.handle_text(agreed, "ขายได้ 900")
    (line,) = lines(agreed)
    chat.handle_action(agreed, f"undo:{line.id}")
    assert lines(agreed) == []


def test_expense_is_acknowledged_but_not_recorded(agreed):
    chat.handle_text(agreed, "จ่ายค่าของ 300")
    assert lines(agreed) == []
    assert "income only" in bot_messages(agreed)[-1].payload["text"]["en"]


def test_future_dates_are_refused(agreed):
    chat.handle_text(agreed, "ขายได้ 500 วันที่ 28")
    assert lines(agreed) == []
    assert "future" in bot_messages(agreed)[-1].payload["text"]["en"]


def test_one_tap_checkin_from_chat(agreed):
    chat.handle_action(agreed, "checkin_good")
    (line,) = lines(agreed)
    assert (line.tier, line.amount_thb) == ("confirmed_estimate", 650)
    assert "confirmed estimate" in bot_messages(agreed)[-1].payload["text"]["en"]


def test_unknown_text_gets_help_not_an_error(agreed):
    chat.handle_text(agreed, "อากาศร้อนจัง")
    reply = bot_messages(agreed)[-1].payload
    assert "did not understand" in reply["text"]["en"]
    assert {r["action"] for r in reply["quick_replies"]} == {
        "charge_start", "summary", "open_passport", "readiness", "statement", "share_start",
    }


def test_help_names_the_features_that_have_no_screen_of_their_own(agreed):
    chat.handle_text(agreed, "อากาศร้อนจัง")
    text = bot_messages(agreed)[-1].payload["text"]
    for word in ("Readiness", "Statements", "See what the lender sees"):
        assert word in text["en"]
    for word in ("ความพร้อม", "ใบสรุปรายได้", "ดูแบบที่ผู้ให้กู้เห็น"):
        assert word in text["th"]
    assert "voice note" not in text["en"]  # offered only when the AI key is set


@pytest.mark.parametrize("action", [r["action"] for r in chat.main_quick_replies()])
def test_every_menu_tile_answers(agreed, action):
    before = len(bot_messages(agreed))
    chat.handle_action(agreed, action)
    assert len(bot_messages(agreed)) > before


def test_chat_page_menu_matches_the_server_menu():
    from pathlib import Path
    import re

    source = (Path(__file__).resolve().parents[1] / "app/static/js/chat.js").read_text()
    menu = source.split("var MENU = [", 1)[1].split("];", 1)[0]
    assert re.findall(r"action: '([a-z_]+)'", menu) == [r["action"] for r in chat.main_quick_replies()]


# --- Cards ------------------------------------------------------------------


def test_summary_card(agreed):
    chat.handle_text(agreed, "ขายได้ 1,200")
    chat.handle_text(agreed, "สรุป")
    card = bot_messages(agreed, "card")[-1].payload
    assert card["title"]["en"] == "Income summary"
    assert card["rows"][0] == {"label": {"th": "วันนี้", "en": "Today"}, "value": "฿1,200"}
    assert card["total"]["value"] == "฿1,200"
    assert any(b.get("url") == "/passport" for b in card["buttons"])


def test_readiness_and_passport_cards(agreed):
    chat.handle_action(agreed, "readiness")
    assert "complete" in bot_messages(agreed, "card")[-1].payload["title"]["en"]
    assert "not a credit decision" in bot_messages(agreed, "card")[-1].payload["note"]["en"]
    chat.handle_action(agreed, "open_passport")
    assert bot_messages(agreed, "card")[-1].payload["title"]["en"] == "Your Financial Passport"


# --- Sharing happens only through the approval button -----------------------


def test_share_request_creates_an_approval_not_a_link(agreed):
    chat.handle_text(agreed, "share with my bank")
    assert agreed.query(db.ShareGrant).count() == 0
    approval = bot_messages(agreed, "approval")[-1].payload
    assert approval["status"] == "pending"
    assert approval["rows"][0]["value"] == "Bank"
    assert [b["decision"] for b in approval["buttons"]] == ["yes", "no"]


def test_typed_yes_cannot_approve(agreed):
    chat.handle_action(agreed, "share_start")
    for text in ("ตกลง", "yes", "I agree", "ยืนยัน แชร์เลย"):
        chat.handle_text(agreed, text)
    assert agreed.query(db.ShareGrant).count() == 0
    assert agreed.query(db.PendingAction).one().status == "pending"


def test_tapping_yes_creates_the_link(agreed):
    action = chat.request_share(agreed, recipient_name="Krung Lender")
    assert chat.decide(agreed, action.id, "yes") == "approved"
    grant = agreed.query(db.ShareGrant).one()
    assert grant.recipient_name == "Krung Lender"
    card = bot_messages(agreed, "card")[-1].payload
    assert card["copy_text"].startswith(config.BASE_URL + "/share/")
    assert bot_messages(agreed, "approval")[-1].payload["status"] == "approved"
    assert agreed.query(db.ActivityLog).filter_by(kind="share_created").count() == 1
    with pytest.raises(chat.ChatError) as error:
        chat.decide(agreed, action.id, "yes")  # cannot be replayed
    assert error.value.status_code == 409
    assert agreed.query(db.ShareGrant).count() == 1


def test_declining_shares_nothing(agreed):
    action = chat.request_share(agreed)
    assert chat.decide(agreed, action.id, "no") == "declined"
    assert agreed.query(db.ShareGrant).count() == 0
    assert bot_messages(agreed, "approval")[-1].payload["status"] == "declined"


def test_expired_approval_cannot_be_used(agreed):
    action = chat.request_share(agreed)
    clock.advance(agreed, hours=1)
    with pytest.raises(chat.ChatError) as error:
        chat.decide(agreed, action.id, "yes")
    assert error.value.status_code == 410
    assert agreed.query(db.ShareGrant).count() == 0


def test_bad_decisions_and_unknown_ids(agreed):
    action = chat.request_share(agreed)
    with pytest.raises(chat.ChatError) as error:
        chat.decide(agreed, action.id, "maybe")
    assert error.value.status_code == 422
    with pytest.raises(chat.ChatError) as error:
        chat.decide(agreed, "act_missing", "yes")
    assert error.value.status_code == 404


# --- Preferences and bad input ----------------------------------------------


def test_pause_stop_and_resume(agreed):
    chat.handle_text(agreed, "pause")
    worker = agreed.get(db.Worker, DEMO_WORKER_ID)
    assert clock.parse_iso(worker.paused_until) > clock.now(agreed) + timedelta(days=6)
    chat.handle_text(agreed, "หยุด")
    assert agreed.get(db.Worker, DEMO_WORKER_ID).contact_consent_at is None
    chat.handle_action(agreed, "resume")
    worker = agreed.get(db.Worker, DEMO_WORKER_ID)
    assert worker.contact_consent_at and worker.paused_until is None


@pytest.mark.parametrize("action", ["", "nope", "income_confirm:abc:2026-11-03", "income_confirm:500:2030-01-01", "nudge:x"])
def test_malformed_actions_raise_422(agreed, action):
    with pytest.raises(chat.ChatError) as error:
        chat.handle_action(agreed, action)
    assert error.value.status_code == 422


def test_empty_text_is_rejected(agreed):
    with pytest.raises(chat.ChatError):
        chat.handle_text(agreed, "   ")


def test_voice_without_a_key_explains_itself(agreed):
    chat.handle_audio(agreed, data=b"abc", mime="audio/m4a")
    assert "optional AI key" in bot_messages(agreed)[-1].payload["text"]["en"]


# --- Regressions from code review -------------------------------------------


def test_typed_figure_replaces_the_estimate_for_the_same_day(agreed):
    chat.handle_action(agreed, "checkin_good")  # a 650 estimate
    chat.handle_text(agreed, "ขายได้ 1200")
    (line,) = lines(agreed)
    assert (line.amount_thb, line.tier) == (1200, "self_declared")
    assert "replaces the ฿650 estimate" in bot_messages(agreed)[-1].payload["text"]["en"]


def test_the_same_message_twice_in_a_moment_is_recorded_once(agreed):
    chat.handle_text(agreed, "ขายได้ 1200")
    chat.handle_text(agreed, "ขายได้ 1200")
    assert [line.amount_thb for line in lines(agreed)] == [1200]
    assert "not added it twice" in bot_messages(agreed)[-1].payload["text"]["en"]
    clock.advance(agreed, hours=1)
    chat.handle_text(agreed, "ขายได้ 1200")  # later on, it is a second sale
    assert [line.amount_thb for line in lines(agreed)] == [1200, 1200]


def test_double_tap_on_confirm_records_once(agreed):
    chat.handle_text(agreed, "450")
    action = bot_messages(agreed)[-1].payload["quick_replies"][0]["action"]
    chat.handle_action(agreed, action)
    chat.handle_action(agreed, action)
    assert [line.amount_thb for line in lines(agreed)] == [450]


@pytest.mark.parametrize("text", ["วันนี้ร้านหยุด", "ปิดร้านพักผ่อน", "the shop will stop early today"])
def test_ordinary_shop_talk_does_not_switch_messages_off(agreed, text):
    before = agreed.get(db.Worker, DEMO_WORKER_ID).contact_consent_at
    chat.handle_text(agreed, text)
    worker = agreed.get(db.Worker, DEMO_WORKER_ID)
    assert worker.contact_consent_at == before and worker.paused_until is None


def test_not_agreeing_is_not_consent(s):
    chat.handle_text(s, "ไม่ตกลง")
    chat.handle_text(s, "I do not agree")
    assert s.get(db.Worker, DEMO_WORKER_ID).consented_at is None


def test_confirming_a_transfer_keeps_its_label_and_the_cash_estimate(agreed):
    chat.handle_action(agreed, "checkin_good")  # a 650 cash estimate for today
    chat.handle_text(agreed, "โอน 500")  # a source word but no income verb: asks first
    action = bot_messages(agreed)[-1].payload["quick_replies"][0]["action"]
    assert action == "income_confirm:500:2026-11-03:transfer"
    chat.handle_action(agreed, action)
    recorded = sorted((line.label, line.amount_thb, line.tier) for line in lines(agreed))
    assert recorded == [("Cash sales", 650, "confirmed_estimate"), ("Transfer sales", 500, "self_declared")]
    with pytest.raises(chat.ChatError):
        chat.handle_action(agreed, "income_confirm:500:2026-11-03:bitcoin")


@pytest.mark.parametrize(
    "text",
    [
        "tell me about the net money today",
        "how much did I make today",
        "what are my earnings this week",
        "วันนี้ได้เท่าไร",
        "รายได้วันนี้",
        "กำไรวันนี้เท่าไหร่",
    ],
)
def test_plain_questions_about_money_get_the_summary(agreed, text):
    chat.handle_text(agreed, "ขายได้ 900")
    chat.handle_text(agreed, text)
    card = bot_messages(agreed, "card")[-1].payload
    assert card["title"]["en"] == "Income summary"
    assert card["rows"][0]["value"] == "฿900"


def test_asking_for_net_or_profit_says_plainly_it_is_income_only(agreed):
    chat.handle_text(agreed, "tell me about the net money today")
    note, card = bot_messages(agreed)[-2:]
    assert "income only" in note.payload["text"]["en"] and "net or profit" in note.payload["text"]["en"]
    assert card.kind == "card"
    chat.handle_text(agreed, "summary")
    assert bot_messages(agreed)[-2].kind != "text" or "income only" not in bot_messages(agreed)[-2].payload["text"]["en"]
