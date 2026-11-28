"""Rule-based Thai/English parser for short chat messages about money.

This is the zero-key path: it needs no model and no downloads. It understands
messages such as "ขายได้ 1,200 วันนี้", "ได้เงินสด ๕๐๐ บาท", "พันสอง", "sold 2.5k
yesterday" and a handful of commands ("สรุป", "summary", "share", "pause").

The parser only reads. Whether something is counted, and in which tier, is
decided elsewhere by plain code.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Optional

_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")

_WORD_DIGITS = {
    "ศูนย์": 0, "หนึ่ง": 1, "เอ็ด": 1, "สอง": 2, "ยี่": 2, "สาม": 3, "สี่": 4,
    "ห้า": 5, "หก": 6, "เจ็ด": 7, "แปด": 8, "เก้า": 9,
}
_UNITS = {"สิบ": 10, "ร้อย": 100, "พัน": 1_000, "หมื่น": 10_000, "แสน": 100_000, "ล้าน": 1_000_000}

_TOKEN_RE = re.compile(
    r"(?P<num>\d[\d,]*(?:\.\d+)?)(?P<k>[kK](?![a-zA-Z]))?"
    r"|(?P<word>" + "|".join(sorted(_WORD_DIGITS, key=len, reverse=True)) + r")"
    r"|(?P<unit>" + "|".join(sorted(_UNITS, key=len, reverse=True)) + r")"
    r"|(?P<space>[ \t]+)"
    r"|(?P<other>.)",
    re.DOTALL,
)

_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?!\d)")
_DAY_RE = re.compile(r"วันที่\s*(\d{1,2})(?!\d)")
_TIME_RE = re.compile(r"(?<!\d)\d{1,2}[:.]\d{2}\s*(?:น\.|น|am|pm)?", re.IGNORECASE)

MAX_AMOUNT = 10_000_000

_INCOME_WORDS = [
    "ขายได้", "ยอดขาย", "ได้เงิน", "รับเงิน", "เงินเข้า", "รายได้", "รายรับ", "ได้มา", "ขาย", "ได้",
    "sold", "sale", "sales", "earned", "earn", "made", "income", "got", "received", "revenue",
]
_EXPENSE_WORDS = [
    "รายจ่าย", "จ่าย", "ซื้อ", "ค่า", "เสียเงิน",
    "spent", "spend", "paid", "pay", "bought", "buy", "expense", "cost",
]
_BAHT_WORDS = ["บาท", "฿", "baht", "thb", "บ."]
# Asking for a payment QR ("เก็บเงิน 350", "qr 350"), as opposed to reporting a sale.
_CHARGE_WORDS = [
    "เก็บเงิน", "รับชำระ", "ขอคิวอาร์", "สร้างคิวอาร์", "คิวอาร์",
    "take payment", "take a payment", "charge", "qr",
]

# Source hints: (keywords, hint, label)
_SOURCES = [
    (["เดลิเวอรี่", "เดลิเวอรี", "ไรเดอร์", "วิ่งงาน", "ส่งอาหาร", "ส่งของ", "delivery", "rider"],
     "delivery", "Delivery income"),
    (["พร้อมเพย์", "โอน", "สแกน", "คิวอาร์", "promptpay", "prompt pay", "qr", "scan", "transfer"],
     "transfer", "Transfer sales"),
    (["เงินสด", "cash"], "cash", "Cash sales"),
]
DEFAULT_LABEL = "Cash sales"

# Commands, checked in this order when the message carries no amount.
_COMMANDS = [
    ("consent", ["ตกลง", "ยอมรับ", "ยินยอม", "agree", "accept", "i agree"]),
    ("stop", ["หยุดส่ง", "เลิกส่ง", "หยุด", "stop"]),
    ("pause", ["พักก่อน", "พัก", "pause"]),
    ("resume", ["กลับมา", "เริ่มใหม่", "resume", "start again"]),
    ("less", ["น้อยลง", "less"]),
    ("more", ["บ่อยขึ้น", "มากขึ้น", "more"]),
    ("charge", ["เก็บเงิน", "รับชำระ", "ขอคิวอาร์", "สร้างคิวอาร์", "take payment", "take a payment"]),
    (
        "summary",
        [
            "สรุป", "ยอดวันนี้", "ยอดรวม", "รายได้วันนี้", "วันนี้ได้", "ได้เท่าไร", "ได้เท่าไหร่", "เท่าไร", "เท่าไหร่",
            "กี่บาท", "กำไร", "สุทธิ", "ยอดเงิน",
            "summary", "total", "how much", "net", "profit", "earnings", "balance", "takings",
            "money today", "income today", "sales today", "made today", "today's", "this week", "so far",
        ],
    ),
    ("statement", ["ใบสรุป", "ใบแจ้ง", "statement", "pdf"]),
    ("share", ["แชร์", "ส่งให้", "share", "send to"]),
    ("passport", ["พาสปอร์ต", "passport"]),
    ("readiness", ["พร้อมกู้", "พร้อมแค่ไหน", "กู้", "loan", "ready"]),
    ("checkin_same", ["เหมือนเดิม", "เหมือนปกติ", "เหมือนทุกวัน", "same as usual", "same"]),
    ("checkin_good", ["ขายดี", "วันนี้ดี", "ดีมาก", "good", "great"]),
    ("checkin_okay", ["พอได้", "เรื่อยๆ", "เรื่อย ๆ", "เฉยๆ", "เฉย ๆ", "okay", "ok", "so so"]),
    ("checkin_slow", ["ขายไม่ดี", "ไม่ค่อยดี", "เงียบ", "slow", "quiet", "bad"]),
    ("help", ["ช่วยด้วย", "ช่วย", "เมนู", "ทำอะไรได้", "help", "menu"]),
    ("greeting", ["สวัสดี", "หวัดดี", "ดีจ้า", "hello", "hi", "hey"]),
]


# Commands that change consent or switch messages off must BE the message, not
# merely appear in it: "วันนี้ร้านหยุด" (the shop is closed today) is not "stop",
# and "ไม่ตกลง" (I do not agree) is not consent.
_STRICT_COMMANDS = {"consent", "stop", "pause", "resume"}
_SHORT_COMMANDS = {"less", "more"}  # only as a short message
_SHORT_COMMAND_MAX = 30
_FILLER_RE = re.compile(
    r"ครับผม|ครับ|ค่ะ|คะ|จ้า|จ้ะ|นะ|หน่อย|ด้วย|เลย|please|pls|thanks|thank you|[\s.!?,…]+"
)


def _is_whole_message(text: str, keywords: list[str]) -> bool:
    core = _FILLER_RE.sub("", text.lower())
    return core in {keyword.replace(" ", "") for keyword in keywords}


@dataclass
class ParsedMessage:
    intent: str  # income | expense | <command name> | unknown
    amount_thb: Optional[int] = None
    date: Optional[str] = None  # YYYY-MM-DD
    label: Optional[str] = None
    source_hint: Optional[str] = None  # cash | transfer | delivery
    confidence: float = 0.0
    raw_text: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def thai_digits_to_arabic(text: str) -> str:
    return text.translate(_THAI_DIGITS)


def _contains(text: str, keyword: str) -> int:
    """Position of `keyword` in `text`, or -1. ASCII keywords need word boundaries."""
    if keyword.isascii():
        match = re.search(r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])", text)
        return match.start() if match else -1
    return text.find(keyword)


def _first_position(text: str, keywords: list[str]) -> int:
    positions = [p for p in (_contains(text, k) for k in keywords) if p >= 0]
    return min(positions) if positions else -1


def _evaluate(tokens: list[tuple[str, object]]) -> Optional[int]:
    """Turn a run of number tokens into baht.

    Handles numerals, Thai number words and the everyday short forms:
    "พันสอง" is 1,200 and "สามพันห้า" is 3,500 (a trailing digit after ร้อย or a
    larger unit means the next unit down), while "ยี่สิบห้า" is 25.
    """
    total = 0.0
    current: Optional[float] = None
    last_unit: Optional[int] = None
    last_kind = ""
    seen_value = False
    for kind, value in tokens:
        if kind in ("num", "word", "ones"):
            if current is not None:
                return None  # two bare numbers in a row: not one amount
            current = float(value)
            seen_value = True
        else:  # unit
            unit = int(value)
            if unit == 1_000_000:
                base = total + (current if current is not None else (1 if total == 0 else 0))
                total = base * unit
            else:
                total += (current if current is not None else 1) * unit
            current = None
            last_unit = unit
            seen_value = True
        last_kind = kind
    if current is not None:
        short_form = (
            last_unit is not None
            and 100 <= last_unit < 1_000_000
            and current < 10
            and last_kind in ("word", "num")
        )
        total += current * (last_unit // 10) if short_form else current
    if not seen_value:
        return None
    amount = int(total + 0.5)
    return amount if 0 < amount <= MAX_AMOUNT else None


def find_amounts(text: str) -> list[tuple[int, int]]:
    """Return `(position, amount_thb)` for each amount found, in order."""
    text = thai_digits_to_arabic(text)
    found: list[tuple[int, int]] = []
    run: list[tuple[str, object]] = []
    run_start = -1

    def flush() -> None:
        nonlocal run, run_start
        if run:
            amount = _evaluate(run)
            if amount is not None:
                found.append((run_start, amount))
        run, run_start = [], -1

    for match in _TOKEN_RE.finditer(text):
        if match.group("num") is not None:
            try:
                number = float(match.group("num").replace(",", ""))
            except ValueError:
                flush()
                continue
            if match.group("k"):
                number *= 1_000
            if run and run[-1][0] in ("num", "word", "ones"):
                flush()
            if not run:
                run_start = match.start()
            run.append(("num", number))
        elif match.group("word") is not None:
            word = match.group("word")
            if run and run[-1][0] in ("num", "word", "ones"):
                flush()
            if not run:
                run_start = match.start()
            run.append(("ones" if word == "เอ็ด" else "word", _WORD_DIGITS[word]))
        elif match.group("unit") is not None:
            if not run:
                run_start = match.start()
            run.append(("unit", _UNITS[match.group("unit")]))
        elif match.group("space") is not None:
            continue  # spaces may sit inside an amount: "2 พัน 5 ร้อย"
        else:
            flush()
    flush()
    return found


def _extract_date(text: str, today: date) -> tuple[str, Optional[date]]:
    """Pull a date out of the text and return the text with it removed."""
    lowered = text.lower()
    relative = [
        ("เมื่อวานซืน", 2), ("วานซืน", 2), ("day before yesterday", 2),
        ("เมื่อวาน", 1), ("yesterday", 1),
        ("วันนี้", 0), ("today", 0),
    ]
    for word, days_back in relative:
        if word in lowered:
            cleaned = re.sub(re.escape(word), " ", text, flags=re.IGNORECASE)
            return cleaned, today - timedelta(days=days_back)

    match = _DATE_RE.search(text)
    if match:
        day, month = int(match.group(1)), int(match.group(2))
        year = today.year
        if match.group(3):
            year = int(match.group(3))
            if year < 100:
                year += 2000
            if year > 2400:  # Buddhist Era
                year -= 543
        try:
            parsed = date(year, month, day)
        except ValueError:
            parsed = None
        if parsed and parsed > today and not match.group(3):
            parsed = date(year - 1, month, day)  # "28/12" typed in January means last year
        return text[: match.start()] + " " + text[match.end():], parsed

    match = _DAY_RE.search(text)
    if match:
        try:
            parsed = date(today.year, today.month, int(match.group(1)))
        except ValueError:
            parsed = None
        return text[: match.start()] + " " + text[match.end():], parsed
    return text, None


def parse_message(text: str, today: date) -> ParsedMessage:
    """Parse one chat message. `today` is the owner's local date."""
    raw = (text or "").strip()
    if not raw:
        return ParsedMessage(intent="unknown", raw_text=raw)

    normalised = thai_digits_to_arabic(raw)
    without_date, when = _extract_date(normalised, today)
    without_time = _TIME_RE.sub(" ", without_date)
    lowered = without_time.lower()
    amounts = find_amounts(without_time)

    if not amounts:
        for intent, keywords in _COMMANDS:
            if intent in _STRICT_COMMANDS:
                if _is_whole_message(normalised, keywords):
                    return ParsedMessage(intent=intent, confidence=0.95, raw_text=raw)
                continue
            if intent in _SHORT_COMMANDS and len(normalised) > _SHORT_COMMAND_MAX:
                continue
            if _first_position(normalised.lower(), keywords) >= 0:
                return ParsedMessage(intent=intent, confidence=0.9, raw_text=raw)
        return ParsedMessage(intent="unknown", raw_text=raw)

    position, amount = amounts[0]
    income_at = _first_position(lowered, _INCOME_WORDS)
    expense_at = _first_position(lowered, _EXPENSE_WORDS)
    has_baht = any(_contains(lowered, w) >= 0 for w in _BAHT_WORDS)

    # "เก็บเงิน 350" or "qr 350" asks for a payment QR. With an income or expense
    # word present ("got 300 by qr") the message is a report, not a request.
    if income_at < 0 and expense_at < 0 and _first_position(lowered, _CHARGE_WORDS) >= 0:
        return ParsedMessage(intent="charge", amount_thb=amount, confidence=0.9, raw_text=raw)

    if expense_at >= 0 and income_at < 0:
        intent, confidence = "expense", 0.85
    elif expense_at >= 0 and income_at >= 0:
        # Both appear: the keyword closest before the amount decides.
        before = [(p, kind) for p, kind in ((income_at, "income"), (expense_at, "expense")) if p <= position]
        intent = max(before)[1] if before else "income"
        confidence = 0.7
    elif income_at >= 0:
        intent, confidence = "income", 0.9
    else:
        intent, confidence = "income", 0.6  # a bare amount: probably a sale, worth confirming
    if has_baht:
        confidence = min(1.0, confidence + 0.05)

    label, hint = DEFAULT_LABEL, None
    for keywords, source_hint, source_label in _SOURCES:
        if _first_position(lowered, keywords) >= 0:
            label, hint = source_label, source_hint
            break

    return ParsedMessage(
        intent=intent,
        amount_thb=amount,
        date=(when or today).isoformat(),
        label=label if intent == "income" else None,
        source_hint=hint,
        confidence=round(confidence, 2),
        raw_text=raw,
    )
