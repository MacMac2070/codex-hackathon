"""Passport summary text: fixed templates, the number check, the empty state and
the model polish step with a mocked transport. Nothing here touches the network."""
from __future__ import annotations

import json
import re

import httpx
import pytest

from lib import config, llm, summary
from lib.summary import (
    allowed_numbers,
    generate_summary,
    numbers_in_text,
    summary_template,
    unsupported_numbers,
)

THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
THAI_LETTER = re.compile(r"[ก-ฮ]")


def fixture_data() -> dict:
    passport = json.loads(config.FIXTURE_PASSPORT.read_text(encoding="utf-8"))
    return {"summary": passport["summary"], "months": passport["months"]}


def make(months=3, stable=3, avg=18000, low=16300, high=20000, share=0.81, flagged=1) -> dict:
    return {
        "summary": {
            "avg_monthly_income_thb": avg,
            "min_month_thb": low,
            "max_month_thb": high,
            "stable_months": stable,
            "months_covered": months,
            "verified_share": share,
            "counted_total_thb": avg * months,
            "flagged_count": flagged,
            "income_streams": 2,
        },
        "months": [{"month": f"2026-{8 + i:02d}", "counted_thb": avg, "verified_thb": low, "in_progress": False} for i in range(months)],
    }


SCENARIOS = {
    "fixture": fixture_data(),
    "steady": make(),
    "fairly steady": make(months=6, stable=4, share=0.667, flagged=0),
    "varies": make(months=5, stable=1, low=4200, high=31000, avg=15250, share=0.5, flagged=3),
    "one month": make(months=1, stable=1, avg=9400, low=9400, high=9400, share=1.0, flagged=0),
    "nothing verified": make(months=2, stable=2, share=0.0, flagged=0),
    "big numbers": make(months=12, stable=12, avg=1234567, low=1000000, high=1500000, share=0.999, flagged=10),
}


def input_numbers(data: dict) -> set[int]:
    """An independent reading of which whole numbers the input contains."""
    s = data["summary"]
    numbers = {int(v) for k, v in s.items() if isinstance(v, int) and not isinstance(v, bool)}
    numbers.add(round(s["verified_share"] * 100))  # a share may be written as a percentage
    for row in data["months"]:
        numbers |= {row["counted_thb"], row["verified_thb"]}
        numbers |= {int(part) for part in row["month"].split("-")}
    return numbers


def numbers_written(text: str) -> set[int]:
    tokens = re.findall(r"\d[\d,]*(?:\.\d+)?", text.translate(THAI_DIGITS))
    return {int(float(token.replace(",", ""))) for token in tokens}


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


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_template_has_no_number_that_is_not_in_the_input(name):
    data = SCENARIOS[name]
    text = generate_summary(data)
    assert set(text) == {"th", "en"}
    for lang in ("th", "en"):
        assert text[lang].strip()
        extra = numbers_written(text[lang]) - input_numbers(data)
        assert not extra, f"{name}/{lang}: {extra} in {text[lang]!r}"
        assert unsupported_numbers(text[lang], data) == []
    assert THAI_LETTER.search(text["th"])
    assert not THAI_LETTER.search(text["en"])


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_template_is_two_or_three_plain_sentences(name):
    en = generate_summary(SCENARIOS[name])["en"]
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", en) if s]
    assert 2 <= len(sentences) <= 3, en
    assert "—" not in en and "–" not in en


def test_fixture_summary_says_how_steady_and_how_much_is_verified():
    text = generate_summary(fixture_data())
    assert text["en"].startswith("Steady income across 3 months, averaging 18,000 baht a month. 81% is verified")
    assert text["th"].startswith("รายได้สม่ำเสมอตลอด 3 เดือน เฉลี่ยเดือนละ 18,000 บาท ยืนยันด้วยข้อมูลการรับเงินแล้ว 81%")
    assert "1 item has a possible issue and is not counted" in text["en"]


def test_unsteady_income_is_described_as_varying_with_its_range():
    en = generate_summary(SCENARIOS["varies"])["en"]
    assert "varies" in en and "4,200" in en and "31,000" in en and "Steady" not in en


def test_no_verified_income_is_said_plainly():
    text = generate_summary(SCENARIOS["nothing verified"])
    assert "None of it is verified" in text["en"]
    assert "%" not in text["en"] and "%" not in text["th"]


@pytest.mark.parametrize(
    "data",
    [
        {"summary": {}, "months": []},
        {"summary": {"months_covered": 0, "avg_monthly_income_thb": 0, "verified_share": 0}, "months": []},
        {"months": []},
        {},
    ],
)
def test_empty_state_is_friendly_and_has_no_numbers(data):
    text = generate_summary(data)
    assert numbers_written(text["th"]) == set() and numbers_written(text["en"]) == set()
    assert "No income is on record yet" in text["en"]
    assert "ยังไม่มีข้อมูลรายได้" in text["th"]


def test_summary_does_not_mention_financial_products():
    for data in SCENARIOS.values():
        en = generate_summary(data)["en"].lower()
        assert not any(word in en for word in ("loan", "borrow", "credit", "should"))


# --- the number check itself ---------------------------------------------------------


def test_numbers_in_text_reads_separators_decimals_and_thai_digits():
    assert numbers_in_text("18,000 baht over 3 months, 81% verified") == ["18000", "3", "81"]
    assert numbers_in_text("เฉลี่ย ๑๘,๐๐๐ บาท") == ["18000"]
    assert numbers_in_text("16.50 and 2026-08") == ["16.5", "2026", "8"]
    assert numbers_in_text("1,850, 2,500") == ["1850", "2500"]
    assert numbers_in_text("no numbers here") == []


def test_allowed_numbers_cover_values_strings_and_percentages():
    allowed = allowed_numbers({"a": 18000, "share": 0.81, "month": "2026-08", "nested": [{"n": 3.0}], "flag": True})
    assert {"18000", "81", "0.81", "2026", "8", "3"} <= allowed
    assert "1" not in allowed  # True is not a number


def test_unsupported_numbers_catches_an_invented_figure():
    data = SCENARIOS["steady"]
    assert unsupported_numbers("Averaging 18,000 baht across 3 months.", data) == []
    assert unsupported_numbers("Averaging 19,000 baht across 3 months.", data) == ["19000"]
    assert unsupported_numbers("ยืนยันแล้ว ๘๒%", data) == ["82"]


# --- model polish (only with a key) ----------------------------------------------------

GOOD = {
    "th": "รายได้สม่ำเสมอตลอด 3 เดือน เฉลี่ยราว 18,000 บาทต่อเดือน โดย 81% ยืนยันด้วยข้อมูลการรับเงินแล้ว และมี 1 รายการที่ยังไม่นับรวม",
    "en": "Income has been steady for 3 months at about 18,000 baht a month. Payment records verify 81% of it, and 1 item is not counted.",
}
INVENTED = {**GOOD, "en": "Income has been steady for 3 months at about 18,500 baht a month. 81% is verified and 1 item is not counted."}


def test_no_key_means_no_model_call():
    # The autouse fixture's transport fails the test if it is ever used.
    assert generate_summary(fixture_data()) == summary_template(fixture_data())


def test_model_wording_is_used_when_it_passes_the_number_check(monkeypatch):
    calls = use_fake_model(monkeypatch, [GOOD])
    assert generate_summary(fixture_data()) == GOOD
    assert len(calls) == 1
    sent = calls[0]["messages"][1]["content"]
    assert "Somchai" not in sent and "summary_text" not in sent  # numbers only, no names


def test_identical_request_is_served_from_the_cache(monkeypatch):
    calls = use_fake_model(monkeypatch, [GOOD])
    generate_summary(fixture_data())
    generate_summary(fixture_data())
    assert len(calls) == 1


def test_invented_number_is_retried_once_then_the_template_is_used(monkeypatch):
    calls = use_fake_model(monkeypatch, [INVENTED])
    assert generate_summary(fixture_data()) == summary_template(fixture_data())
    assert len(calls) == 2
    assert "18500" in calls[1]["messages"][1]["content"]  # the retry names the offending number


def test_retry_can_succeed(monkeypatch):
    calls = use_fake_model(monkeypatch, [INVENTED, GOOD])
    assert generate_summary(fixture_data()) == GOOD
    assert len(calls) == 2


def test_dropping_a_number_from_the_draft_is_rejected(monkeypatch):
    dropped = {"th": GOOD["th"], "en": "Income has been steady for 3 months. Most of it is verified."}
    calls = use_fake_model(monkeypatch, [dropped])
    assert generate_summary(fixture_data()) == summary_template(fixture_data())
    assert len(calls) == 2


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(500, text="down"),
        {"th": "", "en": "Steady income across 3 months."},
        {"en": GOOD["en"]},
        {"th": GOOD["en"], "en": GOOD["en"]},
    ],
)
def test_model_trouble_falls_back_to_the_template(monkeypatch, reply):
    use_fake_model(monkeypatch, [reply])
    assert generate_summary(fixture_data()) == summary_template(fixture_data())


def test_empty_state_never_calls_the_model(monkeypatch):
    calls = use_fake_model(monkeypatch, [GOOD])
    assert "No income is on record yet" in generate_summary({"summary": {}, "months": []})["en"]
    assert calls == []
