"""Rule-based Thai/English parser."""
from datetime import date

import pytest

from lib.parser import find_amounts, parse_message, thai_digits_to_arabic

TODAY = date(2026, 11, 3)


@pytest.mark.parametrize(
    "text, amount",
    [
        ("ขายได้ 1,200 วันนี้", 1200),
        ("ขายได้ ๑,๒๐๐ บาท", 1200),
        ("ได้เงินสด 500 บาท", 500),
        ("sold 2.5k today", 2500),
        ("earned 1200 baht", 1200),
        ("วันนี้ได้ 2พัน", 2000),
        ("ได้ 2 พัน 5 ร้อย", 2500),
        ("ขายได้พันสอง", 1200),
        ("ขายได้สามพันห้า", 3500),
        ("ได้หนึ่งพันสองร้อยบาท", 1200),
        ("ได้สองร้อยห้าสิบ", 250),
        ("ได้ยี่สิบห้าบาท", 25),
        ("ได้สิบเอ็ดบาท", 11),
        ("รายได้หมื่นห้า", 15000),
        ("ขายได้ 1.5 หมื่น", 15000),
        ("ได้ห้าร้อย", 500),
        ("made ฿850", 850),
    ],
)
def test_income_amounts(text, amount):
    parsed = parse_message(text, TODAY)
    assert parsed.intent == "income"
    assert parsed.amount_thb == amount
    assert parsed.raw_text == text


def test_today_is_the_default_date():
    assert parse_message("ขายได้ 900", TODAY).date == "2026-11-03"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("ขายได้ 1,200 วันนี้", "2026-11-03"),
        ("เมื่อวานขายได้ 800", "2026-11-02"),
        ("sold 800 yesterday", "2026-11-02"),
        ("เมื่อวานซืนได้ 700", "2026-11-01"),
        ("ขายได้ 900 วันที่ 1", "2026-11-01"),
        ("ได้ 650 เมื่อ 28/10", "2026-10-28"),
        ("ได้ 650 วันที่ 28/10/2569", "2026-10-28"),
    ],
)
def test_dates(text, expected):
    parsed = parse_message(text, TODAY)
    assert parsed.date == expected
    assert parsed.amount_thb in (1200, 800, 700, 900, 650)


def test_a_date_is_not_mistaken_for_the_amount():
    parsed = parse_message("28/10 ขายได้ 650", TODAY)
    assert parsed.amount_thb == 650
    assert parsed.date == "2026-10-28"


def test_a_time_is_not_mistaken_for_the_amount():
    assert parse_message("14:30 ขายได้ 420 บาท", TODAY).amount_thb == 420


@pytest.mark.parametrize(
    "text, hint, label",
    [
        ("ได้เงินสด 500", "cash", "Cash sales"),
        ("ลูกค้าโอนมา 350", "transfer", "Transfer sales"),
        ("got 300 by promptpay", "transfer", "Transfer sales"),
        ("วิ่งงานได้ 900", "delivery", "Delivery income"),
        ("ขายได้ 1,000", None, "Cash sales"),
    ],
)
def test_source_hints(text, hint, label):
    parsed = parse_message(text, TODAY)
    assert parsed.source_hint == hint
    assert parsed.label == label


@pytest.mark.parametrize("text", ["จ่ายค่าของ 300", "ซื้อหมู 1,500 บาท", "spent 200 on gas", "paid 450"])
def test_expenses_are_not_income(text):
    parsed = parse_message(text, TODAY)
    assert parsed.intent == "expense"
    assert parsed.label is None


def test_bare_amount_is_income_with_low_confidence():
    parsed = parse_message("1200", TODAY)
    assert parsed.intent == "income"
    assert parsed.confidence < 0.7
    assert parse_message("ขายได้ 1200 บาท", TODAY).confidence > 0.9


@pytest.mark.parametrize(
    "text, intent",
    [
        ("สรุป", "summary"),
        ("summary please", "summary"),
        ("ขอดูพาสปอร์ต", "passport"),
        ("share with my lender", "share"),
        ("แชร์ให้ธนาคาร", "share"),
        ("หยุด", "stop"),
        ("pause", "pause"),
        ("ส่งน้อยลงหน่อย", "less"),
        ("ตกลง", "consent"),
        ("I agree", "consent"),
        ("เหมือนเดิม", "checkin_same"),
        ("วันนี้ขายดี", "checkin_good"),
        ("เงียบมาก", "checkin_slow"),
        ("สวัสดีครับ", "greeting"),
        ("hello", "greeting"),
        ("help", "help"),
    ],
)
def test_commands(text, intent):
    assert parse_message(text, TODAY).intent == intent


@pytest.mark.parametrize("text", ["", "   ", "อากาศร้อนจัง", "this is nice"])
def test_unknown(text):
    parsed = parse_message(text, TODAY)
    assert parsed.intent == "unknown"
    assert parsed.amount_thb is None


def test_english_keywords_need_word_boundaries():
    # "hi" inside "this" and "ok" inside "book" must not trigger commands.
    assert parse_message("this book", TODAY).intent == "unknown"


def test_out_of_range_amounts_are_ignored():
    assert parse_message("ขายได้ 99,999,999,999", TODAY).amount_thb is None


def test_helpers():
    assert thai_digits_to_arabic("๑๒๓") == "123"
    assert [a for _, a in find_amounts("ได้ 300 กับ 450")] == [300, 450]
