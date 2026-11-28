"""Nudge wording: every template, the number check, tone rules and the model
polish step with a mocked transport. Nothing here touches the network."""
from __future__ import annotations

import json
import re
import typing

import httpx
import pytest

from lib import config, llm, summary
from lib.nudge_text import BANNED_TERMS, NUDGE_TYPES, generate_nudge_text, nudge_template
from lib.summary import unsupported_numbers
from lib.types import NudgeType

THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
THAI_LETTER = re.compile(r"[ก-ฮ]")

SAMPLES: dict[str, list[dict]] = {
    "missing_evidence": [
        {"label": "Delivery app payouts", "amount_thb": 7200, "period_end": "2026-09-30", "statement_covered": False},
        {"label": "Delivery app payouts", "amount_thb": 7200, "period_end": "2026-09-30", "statement_covered": True},
    ],
    "flagged_line": [
        {"label": "Courier app payouts", "amount_thb": 6500, "flags": ["possible_edit", "total_mismatch"]},
        {"label": "Week 2", "amount_thb": 1850, "flags": ["duplicate"]},
        {"label": "Market stall", "amount_thb": 900, "flags": ["date_mismatch"]},
        {"label": "Market stall", "amount_thb": 900, "flags": []},
    ],
    "link_viewed": [{"recipient_name": "Community Bank", "viewed_at_bkk": "14:32"}, {"recipient_name": "Khun Ploy", "viewed_at_bkk": "09:05"}],
    "link_expiring": [
        {"recipient_name": "Community Bank", "days_left": 2},
        {"recipient_name": "Community Bank", "days_left": 1},
        {"recipient_name": "Community Bank", "days_left": 0},
    ],
    "income_change": [{"latest_month": "2026-10", "latest_thb": 12400, "average_thb": 18000, "percent_below": 31}],
    "weekly_brief": [
        {
            "week_total_thb": 4350,
            "by_source": [{"label": "Ride-hailing app", "amount_thb": 2500}, {"label": "Delivery app", "amount_thb": 1850}],
            "verified_share_pct": 81,
            "needs_you": 1,
        },
        {"week_total_thb": 12650, "by_source": [{"label": "PromptPay", "amount_thb": 12650}], "verified_share_pct": 100, "needs_you": 0},
        {"week_total_thb": 0, "by_source": [], "verified_share_pct": 0, "needs_you": 3},
    ],
    "daily_checkin": [{"usual_thb": 650}, {"usual_thb": 0}],
    "missing_day": [{"date": "2026-11-26", "usual_thb": 650}, {"date": "2026-11-26", "usual_thb": 0}],
    "loan_readiness": [
        {"percent": 80, "top_tip": {"th": "เพิ่มรายการเดินบัญชีของเดือนล่าสุด", "en": "Add the bank statement for the latest month."}},
        {"percent": 100, "top_tip": {"th": "", "en": ""}},
    ],
}
CASES = [(kind, data) for kind, variants in SAMPLES.items() for data in variants]
CASE_IDS = [f"{kind}-{i}" for kind, variants in SAMPLES.items() for i in range(len(variants))]


def input_numbers(value) -> set[int]:
    """An independent reading of which whole numbers the data contains."""
    if isinstance(value, bool) or value is None:
        return set()
    if isinstance(value, (int, float)):
        return {int(value)}
    if isinstance(value, str):
        return {int(token) for token in re.findall(r"\d+", value.translate(THAI_DIGITS))}
    if isinstance(value, dict):
        return set().union(*[input_numbers(v) for v in value.values()]) if value else set()
    return set().union(*[input_numbers(v) for v in value]) if value else set()


def numbers_written(text: str) -> set[int]:
    tokens = re.findall(r"\d[\d,]*", text.translate(THAI_DIGITS))
    return {int(token.replace(",", "")) for token in tokens}


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    def refuse(request):
        raise AssertionError("the network must not be called without a key")

    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(refuse))
    summary._CACHE.clear()
    yield
    summary._CACHE.clear()


def use_fake_model(monkeypatch, replies: list) -> list:
    calls: list = []

    def handler(request):
        calls.append(json.loads(request.content))
        reply = replies[min(len(calls), len(replies)) - 1]
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}]})

    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(handler))
    return calls


# --- templates -------------------------------------------------------------------


def test_there_is_a_template_for_all_nine_types():
    assert set(NUDGE_TYPES) == set(typing.get_args(NudgeType))
    assert len(NUDGE_TYPES) == 9
    assert set(SAMPLES) == set(NUDGE_TYPES)


@pytest.mark.parametrize("kind, data", CASES, ids=CASE_IDS)
def test_template_works_and_passes_the_number_check(kind, data):
    text = generate_nudge_text(kind, data)
    assert set(text) == {"th", "en"}
    for lang in ("th", "en"):
        assert text[lang].strip()
        extra = numbers_written(text[lang]) - input_numbers(data)
        assert not extra, f"{kind}/{lang}: {extra} in {text[lang]!r}"
        assert unsupported_numbers(text[lang], data) == []
    assert THAI_LETTER.search(text["th"])


@pytest.mark.parametrize("kind, data", CASES, ids=CASE_IDS)
def test_template_is_one_or_two_neutral_sentences(kind, data):
    en = generate_nudge_text(kind, data)["en"]
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", en) if s]
    assert 1 <= len(sentences) <= 2, en
    assert "!" not in en and "—" not in en and "–" not in en
    lowered = en.lower()
    for pressure in ("must", "urgent", "immediately", "hurry", "last chance", "act now", "you should", "don't miss"):
        assert pressure not in lowered, en


@pytest.mark.parametrize("kind, data", CASES, ids=CASE_IDS)
def test_template_never_recommends_borrowing_or_a_product(kind, data):
    text = generate_nudge_text(kind, data)
    for term in BANNED_TERMS:
        assert term.lower() not in text["en"].lower(), (term, text["en"])
        assert term not in text["th"], (term, text["th"])


@pytest.mark.parametrize("kind", NUDGE_TYPES)
def test_template_survives_missing_data(kind):
    for data in ({}, None):
        text = generate_nudge_text(kind, data)
        assert text["th"].strip() and text["en"].strip()
        assert numbers_written(text["en"]) <= {0} and numbers_written(text["th"]) <= {0}


def test_unknown_type_raises_value_error():
    with pytest.raises(ValueError, match="unknown nudge type"):
        generate_nudge_text("surprise_offer", {})
    with pytest.raises(ValueError):
        nudge_template("", {})


# --- what each type says -------------------------------------------------------------


def test_missing_evidence_asks_for_the_right_thing():
    not_covered, covered = (generate_nudge_text("missing_evidence", d) for d in SAMPLES["missing_evidence"])
    assert "statement covering the days after 30 September" in not_covered["en"]
    assert "หลังวันที่ 30 ก.ย." in not_covered["th"]
    assert "another account" in covered["en"] and "statement covering" not in covered["en"]
    assert "อีกบัญชีหนึ่ง" in covered["th"]
    for text in (not_covered, covered):
        assert "7,200" in text["en"] and "Delivery app payouts" in text["en"] and "7,200" in text["th"]


def test_flagged_line_is_a_possible_issue_never_an_accusation():
    for data in SAMPLES["flagged_line"]:
        text = generate_nudge_text("flagged_line", data)
        assert "possible issue" in text["en"] and "not counted" in text["en"]
        assert "ข้อสังเกต" in text["th"]
        for word in ("fake", "forged", "fraud", "you edited", "you changed", "tampered", "doctored"):
            assert word not in text["en"].lower()
    both = generate_nudge_text("flagged_line", SAMPLES["flagged_line"][0])["en"]
    assert "may have been re-saved or changed" in both and "do not add up to the printed total" in both


def test_link_messages_name_the_recipient_and_the_time():
    viewed = generate_nudge_text("link_viewed", SAMPLES["link_viewed"][0])
    assert "Community Bank opened your Passport link at 14:32" in viewed["en"]
    assert "Community Bank" in viewed["th"] and "14:32" in viewed["th"]
    two, one, today = (generate_nudge_text("link_expiring", d)["en"] for d in SAMPLES["link_expiring"])
    assert "expires in 2 days" in two and "expires in 1 day." in one and "expires today" in today


def test_income_change_and_weekly_brief_carry_their_numbers():
    change = generate_nudge_text("income_change", SAMPLES["income_change"][0])
    assert "October" in change["en"] and "12,400" in change["en"] and "31%" in change["en"] and "18,000" in change["en"]
    assert "ตุลาคม" in change["th"]
    brief = generate_nudge_text("weekly_brief", SAMPLES["weekly_brief"][0])
    assert "4,350 baht (Ride-hailing app 2,500, Delivery app 1,850)" in brief["en"]
    assert "81% is verified" in brief["en"] and "1 item is waiting" in brief["en"]
    quiet = generate_nudge_text("weekly_brief", SAMPLES["weekly_brief"][1])["en"]
    assert "nothing needs your attention" in quiet
    empty = generate_nudge_text("weekly_brief", SAMPLES["weekly_brief"][2])["en"]
    assert "No income is recorded for this week yet" in empty and "3 items are waiting" in empty


def test_checkin_missing_day_and_readiness():
    assert "about 650 baht" in generate_nudge_text("daily_checkin", SAMPLES["daily_checkin"][0])["en"]
    assert "baht" not in generate_nudge_text("daily_checkin", SAMPLES["daily_checkin"][1])["en"]
    day = generate_nudge_text("missing_day", SAMPLES["missing_day"][0])
    assert "26 November" in day["en"] and "day off" in day["en"] and "26 พ.ย." in day["th"]
    ready = generate_nudge_text("loan_readiness", SAMPLES["loan_readiness"][0])
    assert "80% complete" in ready["en"] and "Add the bank statement for the latest month." in ready["en"]
    assert "80%" in ready["th"] and "เพิ่มรายการเดินบัญชีของเดือนล่าสุด" in ready["th"]
    no_tip = generate_nudge_text("loan_readiness", SAMPLES["loan_readiness"][1])["en"]
    assert no_tip == "Your readiness checklist is now 100% complete."


# --- model polish (only with a key) ----------------------------------------------------

CHECKIN = SAMPLES["daily_checkin"][0]
GOOD = {"th": "วันนี้เป็นอย่างไรบ้าง ปกติคุณได้ราว 650 บาทต่อวัน แตะครั้งเดียวก็บันทึกได้เลย", "en": "How did today go? You usually make about 650 baht a day, and one tap records it."}


def test_no_key_uses_the_template_without_calling_anything():
    assert generate_nudge_text("daily_checkin", CHECKIN) == nudge_template("daily_checkin", CHECKIN)


def test_model_wording_is_used_when_it_passes_the_checks(monkeypatch):
    calls = use_fake_model(monkeypatch, [GOOD])
    assert generate_nudge_text("daily_checkin", CHECKIN) == GOOD
    assert len(calls) == 1
    assert json.loads(calls[0]["messages"][1]["content"])["type"] == "daily_checkin"


@pytest.mark.parametrize(
    "bad_en",
    [
        "How did today go? You usually make about 700 baht a day, and one tap records it.",  # invented number
        "How did today go? One tap records it.",  # dropped the number
        "You usually make about 650 baht a day. A small loan could help on slow days.",  # financial product
        "You usually make about 650 baht a day. You could borrow against it.",
    ],
)
def test_model_wording_that_breaks_a_rule_is_replaced_by_the_template(monkeypatch, bad_en):
    calls = use_fake_model(monkeypatch, [{"th": GOOD["th"], "en": bad_en}])
    assert generate_nudge_text("daily_checkin", CHECKIN) == nudge_template("daily_checkin", CHECKIN)
    assert len(calls) == 2  # one retry, then the template


def test_thai_financial_product_terms_are_rejected_too(monkeypatch):
    use_fake_model(monkeypatch, [{"th": "ปกติคุณได้ราว 650 บาทต่อวัน ลองขอสินเชื่อดูไหม", "en": GOOD["en"]}])
    assert generate_nudge_text("daily_checkin", CHECKIN) == nudge_template("daily_checkin", CHECKIN)


def test_model_failure_falls_back_to_the_template(monkeypatch):
    use_fake_model(monkeypatch, [httpx.Response(500, text="down")])
    assert generate_nudge_text("daily_checkin", CHECKIN) == nudge_template("daily_checkin", CHECKIN)
