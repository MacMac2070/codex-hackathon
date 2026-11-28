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
    # Sharing lives in Settings and on the Passport page, not in the quick actions.
    assert {r["action"] for r in reply["quick_replies"]} == {
        "charge_start", "summary", "open_passport", "readiness", "statement",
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


# --- Money out and net -------------------------------------------------------


def expenses(session):
    return session.query(db.Expense).filter_by(worker_id=DEMO_WORKER_ID).all()


def test_a_typed_expense_is_recorded_as_money_out_not_income(agreed):
    chat.handle_text(agreed, "ขายได้ 1,200")
    chat.handle_text(agreed, "จ่ายค่าของ 300")
    assert [line.amount_thb for line in lines(agreed)] == [1200]  # income is untouched
    (expense,) = expenses(agreed)
    assert (expense.amount_thb, expense.label, expense.spent_on) == (300, "Ingredients", "2026-11-03")
    reply = bot_messages(agreed)[-1].payload
    assert "Recorded expense ฿300 · Ingredients · today" in reply["text"]["en"]
    assert "in ฿1,200, out ฿300, net ฿900" in reply["text"]["en"]
    assert reply["quick_replies"][0]["action"] == f"undo_expense:{expense.id}"


@pytest.mark.parametrize(
    "text, label",
    [
        ("spent 200 on gas", "Fuel"),
        ("จ่ายค่าเช่าที่ 3000", "Stall rent"),
        ("paid 450 wages", "Wages"),
        ("ซื้อถุง 120", "Packaging"),
        ("paid 90", "Other expenses"),
        ("spent 60 on the current bill", "Other expenses"),  # "rent" inside "current" is not rent
    ],
)
def test_expense_categories(agreed, text, label):
    chat.handle_text(agreed, text)
    assert [e.label for e in expenses(agreed)] == [label]


def test_undo_and_double_send_of_an_expense(agreed):
    chat.handle_text(agreed, "จ่ายค่าของ 300")
    chat.handle_text(agreed, "จ่ายค่าของ 300")  # sent twice in a moment
    (expense,) = expenses(agreed)
    assert "not added it twice" in bot_messages(agreed)[-1].payload["text"]["en"]
    chat.handle_action(agreed, f"undo_expense:{expense.id}")
    assert expenses(agreed) == []
    chat.handle_action(agreed, f"undo_expense:{expense.id}")  # already gone: a calm reply, no error
    assert "not found" in bot_messages(agreed)[-1].payload["text"]["en"]


def test_money_summary_shows_in_out_and_net(agreed):
    chat.handle_text(agreed, "ขายได้ 1,200")
    chat.handle_text(agreed, "จ่ายค่าของ 300")
    chat.handle_text(agreed, "สรุป")
    card = bot_messages(agreed, "card")[-1].payload
    assert card["title"]["en"] == "Money summary"
    values = {row["label"]["en"]: row["value"] for row in card["rows"]}
    assert values["Money in today"] == "฿1,200"
    assert values["Money out today"] == "฿300"
    assert values["Net today"] == "฿900"
    assert card["total"] == {"label": {"th": "คงเหลือ 7 วัน", "en": "Net, last 7 days"}, "value": "฿900"}
    assert "not verified profit" in card["note"]["en"]
    assert any(b.get("url") == "/ledger" for b in card["buttons"])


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
    assert card["title"]["en"] == "Money summary"
    assert card["rows"][0]["value"] == "฿900"


def test_a_model_answer_is_used_only_if_its_numbers_are_in_the_ledger(agreed, monkeypatch):
    from lib import ledger, llm

    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    chat.handle_text(agreed, "ขายได้ 900")
    context = ledger.ai_context(agreed)
    question = "was today better than usual?"

    monkeypatch.setattr(llm, "complete_json", lambda *a, **k: {"th": "วันนี้เงินเข้า 900 บาท", "en": "Today you took in 900 baht."})
    answer = chat.answer_question(question, context)
    assert answer == {"th": "วันนี้เงินเข้า 900 บาท", "en": "Today you took in 900 baht."}
    chat.handle_text(agreed, question, answer=answer)
    assert bot_messages(agreed)[-1].payload["text"]["en"] == "Today you took in 900 baht."

    monkeypatch.setattr(llm, "complete_json", lambda *a, **k: {"th": "วันนี้ได้ 5,000 บาท", "en": "You made 5,000 baht."})
    assert chat.answer_question(question, context) is None  # 5,000 is nowhere in the ledger

    def broken(*args, **kwargs):
        raise llm.LLMError("boom")

    monkeypatch.setattr(llm, "complete_json", broken)
    assert chat.answer_question(question, context) is None
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    assert chat.answer_question(question, context) is None  # no key, no model

