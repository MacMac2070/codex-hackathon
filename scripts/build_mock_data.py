"""Write `mock_data.json`: all of the demo's mock data in one file.

Run from the repo root:  python scripts/build_mock_data.py

The app reads that file (see `lib/mockdata.py`). Every section in it says
whether the app uses it and how, so it can be shown in a demo as it is. All of it
is synthetic: invented names, amounts and account numbers.

The file is generated so that it is reproducible, but it is the file the app
reads, not this script: edit a value in `mock_data.json`, tap "Load demo data"
and the app shows the change.
"""
from __future__ import annotations

import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import make_expected  # noqa: E402  (the evidence documents come from the same source)

OUT = ROOT / "mock_data.json"

# The owner's linked accounts (synthetic). The stall QR pays into the first; a
# second QR on the delivery bag pays into the second. Bank names are plain text.
BANK_ACCOUNTS = [
    {"bank": "KBANK", "last4": "1234", "promptpay_kind": "phone", "promptpay_last4": "5678", "nickname": "Shop account", "on_qr": True},
    {"bank": "SCB", "last4": "5521", "promptpay_kind": "id_card", "promptpay_last4": "0912", "nickname": "Delivery bag QR", "on_qr": False},
    {"bank": "KTB", "last4": "8830", "promptpay_kind": "none", "promptpay_last4": None, "nickname": "Savings", "on_qr": False},
]

FIRST_DAY = date(2026, 8, 1)
TODAY = date(2026, 11, 3)  # a Tuesday on the demo clock
DEMO_NOW = "2026-11-03T18:30:00+07:00"
FORGOTTEN_CASH_DAYS = {date(2026, 8, 17), date(2026, 9, 8), date(2026, 9, 21), date(2026, 10, 13), date(2026, 11, 2)}
SLOW_WEEK = (date(2026, 10, 24), date(2026, 10, 30))  # a rainy week late in the month

LOAN_PRODUCTS = [
    {
        "id": "nano_business",
        "kind": "nano_finance",
        "name": {"th": "สินเชื่อนาโนเพื่อประกอบอาชีพ (ตัวอย่าง)", "en": "Nano business loan (example)"},
        "min_amount_thb": 5000,
        "max_amount_thb": 100000,
        "rate_ceiling_pct": 33,
        "term_months": 24,
        "requirements": {
            "th": "บัตรประชาชน และหลักฐานรายได้ย้อนหลัง 3 ถึง 6 เดือน ใช้ข้อมูลทางเลือกได้ ไม่ต้องมีสลิปเงินเดือน",
            "en": "ID card and 3 to 6 months of income evidence. Alternative data is accepted; no payslip needed.",
        },
        "rules": {"min_months_history": 3, "min_avg_monthly_income_thb": 8000, "min_verified_share": 0.3, "min_stable_ratio": 0.66, "income_multiple": 3},
    },
    {
        "id": "digital_personal",
        "kind": "digital_personal_loan",
        "name": {"th": "สินเชื่อส่วนบุคคลดิจิทัล (ตัวอย่าง)", "en": "Digital personal loan (example)"},
        "min_amount_thb": 1000,
        "max_amount_thb": 20000,
        "rate_ceiling_pct": 25,
        "term_months": 6,
        "requirements": {
            "th": "สมัครผ่านแอป ใช้ประวัติรายได้จากแพลตฟอร์มและรายการเดินบัญชี 3 เดือนขึ้นไป",
            "en": "Applied for in an app, using platform earnings history and 3 or more months of statements.",
        },
        "rules": {"min_months_history": 3, "min_avg_monthly_income_thb": 5000, "min_verified_share": 0.3, "min_stable_ratio": 0.5, "income_multiple": 1},
    },
    {
        "id": "motorcycle_title",
        "kind": "vehicle_title_loan",
        "name": {"th": "สินเชื่อจำนำทะเบียนรถจักรยานยนต์ (ตัวอย่าง)", "en": "Motorcycle title loan (example)"},
        "min_amount_thb": 3000,
        "max_amount_thb": 50000,
        "rate_ceiling_pct": 24,
        "term_months": 24,
        "requirements": {
            "th": "ใช้เล่มทะเบียนรถเป็นหลักประกัน วงเงินจริงขึ้นกับมูลค่ารถ บันทึกรายได้ช่วยประกอบการพิจารณา",
            "en": "The registration book is the security. The real amount depends on the vehicle's value; an income record supports the application.",
        },
        "rules": {"min_months_history": 2, "min_avg_monthly_income_thb": 6000, "min_verified_share": 0.0, "min_stable_ratio": 0.5, "income_multiple": 2},
    },
    {
        "id": "pico_local",
        "kind": "pico_finance",
        "name": {"th": "สินเชื่อพิโกไฟแนนซ์ในจังหวัด (ตัวอย่าง)", "en": "Local pico loan (example)"},
        "min_amount_thb": 1000,
        "max_amount_thb": 50000,
        "rate_ceiling_pct": 36,
        "term_months": 12,
        "requirements": {
            "th": "ผู้กู้ต้องอยู่อาศัยหรือทำงานในจังหวัดเดียวกับผู้ให้กู้ ใช้ประวัติรายได้ระยะสั้นได้",
            "en": "The borrower must live or work in the lender's province. A short income history is accepted.",
        },
        "rules": {"min_months_history": 1, "min_avg_monthly_income_thb": 4000, "min_verified_share": 0.0, "min_stable_ratio": 0.0, "income_multiple": 2},
    },
]


def _round(value: float, step: int) -> int:
    return max(step, int(round(value / step)) * step)


def evidence_documents() -> list[dict]:
    items = []
    for stem, source, year, month, weekly, total, confs in make_expected.PLATFORM:
        name = f"{stem}.png"
        items.append(
            {
                "filename": name,
                "file": f"data/synthetic/{name}",
                "used_by_app": True,
                "note": (
                    "The doctored one: the printed total says 6,500 but the items add up to 5,600, and the image was re-saved by an editor. The app flags it and does not count it."
                    if "doctored" in stem
                    else "Loaded by Load demo data."
                ),
                "extracted": make_expected.platform_doc(source, year, month, weekly, total, confs),
            }
        )
    for stem, year, month, credits in make_expected.STATEMENTS:
        doc = make_expected.statement_doc(year, month, credits)
        items.append(
            {"filename": f"{stem}.pdf", "file": f"data/synthetic/{stem}.pdf", "used_by_app": True, "note": "Loaded by Load demo data.", "extracted": doc}
        )
        items.append(
            {
                "filename": f"{stem}.csv",
                "file": f"data/synthetic/{stem}.csv",
                "used_by_app": False,
                "note": "The same statement as a CSV, for uploading by hand. The app reads a CSV with plain code, so it reads the file itself, not this block.",
                "extracted": doc,
            }
        )
    return items


def daily_data() -> tuple[list[dict], list[dict], list[dict]]:
    """Daily income and expenses from 1 August to the day before the demo's today."""
    rng = random.Random(2026)
    income: list[dict] = []
    expenses: list[dict] = []
    day = FIRST_DAY
    while day < TODAY:
        iso = day.isoformat()
        factor = 1.25 if day.weekday() >= 5 else 1.0
        if SLOW_WEEK[0] <= day <= SLOW_WEEK[1]:
            factor *= 0.5
        payments = rng.randint(3, 8)
        income.append(
            {
                "date": iso,
                "label": "PromptPay sales",
                "amount_thb": _round(rng.uniform(300, 460) * factor, 5),
                "source_type": "promptpay",
                "note": f"{payments} PromptPay payments (simulated)",
                # Weekend orders come in on the delivery-bag QR, which pays into SCB.
                # Decided by the day, not the random generator, so every amount stays as it was.
                "into": "SCB:5521" if day.weekday() >= 5 else "KBANK:1234",
            }
        )
        # Ingredients are roughly a third of a day's sales; fuel once a week; the
        # market stall fee is paid weekly, as is common for a market pitch.
        amount = _round(rng.uniform(260, 360) * factor, 10)
        expenses.append({"date": iso, "label": "Ingredients", "amount_thb": amount, "note": f"จ่ายค่าของ {amount:,}"})
        if day.weekday() == 2:
            amount = _round(rng.uniform(280, 360), 10)
            expenses.append({"date": iso, "label": "Fuel", "amount_thb": amount, "note": f"เติมน้ำมัน {amount:,}"})
        if day.weekday() == 0:
            expenses.append({"date": iso, "label": "Stall rent", "amount_thb": 700, "note": "จ่ายค่าเช่าแผงรายสัปดาห์ 700"})
        if day not in FORGOTTEN_CASH_DAYS:
            cash = _round(rng.uniform(430, 610) * factor, 10)
            if rng.random() < 0.6:
                income.append({"date": iso, "label": "Cash sales", "amount_thb": cash, "source_type": "checkin", "note": "check-in: same"})
            else:
                income.append({"date": iso, "label": "Cash sales", "amount_thb": cash, "source_type": "self_declared", "note": f"ขายได้ {cash:,}"})
        day += timedelta(days=1)
    today_payments = [
        {"date": TODAY.isoformat(), "label": "PromptPay sales", "amount_thb": 120, "source_type": "promptpay", "note": "PromptPay payment at 11:42 (simulated)"},
        {"date": TODAY.isoformat(), "label": "PromptPay sales", "amount_thb": 85, "source_type": "promptpay", "note": "PromptPay payment at 13:05 (simulated)"},
    ]
    return income, expenses, today_payments


def build() -> dict:
    income, expenses, today_payments = daily_data()
    fixture = json.loads((ROOT / "fixtures" / "passport.json").read_text(encoding="utf-8"))
    expected = {k: v for k, v in fixture["summary"].items() if k != "summary_text"}
    return {
        "about": {
            "what": "All of the mock data behind the Ruam demo, in one file.",
            "synthetic": "Every name, amount and account number here is invented. No real person, bank or platform data.",
            "is_it_used": "Yes. The app reads this file. Each section below has used_by_app (true or false) and says how.",
            "try_it": "Change a number here, tap Load demo data in the app, and the app shows the change.",
            "regenerate": "python scripts/build_mock_data.py",
        },
        "owner": {
            "used_by_app": True,
            "how": "Load demo data sets the owner's name from here.",
            "id": "demo-worker-1",
            "display_name": "Somchai K.",
            "business": "Grilled-pork stall in Bangkok: cash, PromptPay QR and two delivery apps (invented).",
        },
        "demo_clock": {
            "used_by_app": True,
            "how": "Load demo data sets the app's clock to this moment, so the demo always starts on the same evening.",
            "now": DEMO_NOW,
        },
        "evidence_documents": {
            "used_by_app": True,
            "how": (
                "Load demo data runs the ten files marked used_by_app through the real pipeline. With no AI key the app "
                "takes each file's contents from its 'extracted' block here, and says so in the app: 'read from sample data "
                "(simulated)'. The image and PDF files are in data/synthetic/. The tamper check reads the real image file."
            ),
            "items": evidence_documents(),
        },
        "self_declared_lines": {
            "used_by_app": True,
            "how": "Load demo data adds these as income the owner entered by hand.",
            "items": [{"label": "Tutoring", "amount_thb": 3000, "month": "2026-09"}],
        },
        "daily_income": {
            "used_by_app": True,
            "how": (
                "Load demo data records each row as one income line. source_type decides the tier: promptpay is "
                "payment-verified, checkin is a confirmed estimate, self_declared is self-declared. A few days have no "
                "cash row on purpose (the owner forgot), and the last week of October is slow."
            ),
            "items": income,
        },
        "todays_payments": {
            "used_by_app": True,
            "how": "Load demo data records these as today's PromptPay payments, so the evening check-in has something to mention.",
            "items": today_payments,
        },
        "expenses": {
            "used_by_app": True,
            "how": "Load demo data records each row as money out. Expenses are self-declared and feed the net figures and the ledger, not the Passport.",
            "items": expenses,
        },
        "bank_accounts": {
            "used_by_app": True,
            "how": (
                "Load demo data links these accounts (simulated; synthetic numbers, bank names as text only). The first is the "
                "default for QR payments. PromptPay rows go into the account named in each row's 'into', or the default. "
                "The bank statements in the sample files are for ****1234, so their deposits show under that account."
            ),
            "items": BANK_ACCOUNTS,
        },
        "loan_products": {
            "used_by_app": True,
            "how": "The lender view matches the Passport against these. They are illustrative product types with no brand names, not real offers.",
            "items": LOAN_PRODUCTS,
        },
        "expected_results": {
            "used_by_app": False,
            "how": (
                "Not read by the app. This is the answer the ten evidence files plus the Tutoring line must produce on their "
                "own (without the daily rows), and the automated tests check it."
            ),
            "summary": expected,
        },
    }


def _flat(value) -> bool:
    return isinstance(value, dict) and not any(isinstance(v, (dict, list)) for v in value.values())


def dump(value, indent: int = 0) -> str:
    """JSON that reads well on a screen: flat rows take one line each."""
    pad, inner = "  " * indent, "  " * (indent + 1)
    if isinstance(value, dict):
        if not value:
            return "{}"
        parts = [f"{inner}{json.dumps(key, ensure_ascii=False)}: {dump(item, indent + 1)}" for key, item in value.items()]
        return "{\n" + ",\n".join(parts) + "\n" + pad + "}"
    if isinstance(value, list):
        if not value:
            return "[]"
        if all(_flat(item) or not isinstance(item, (dict, list)) for item in value):
            parts = [inner + json.dumps(item, ensure_ascii=False) for item in value]
        else:
            parts = [inner + dump(item, indent + 1) for item in value]
        return "[\n" + ",\n".join(parts) + "\n" + pad + "]"
    return json.dumps(value, ensure_ascii=False)


def render() -> str:
    return dump(build()) + "\n"


def main() -> None:
    text = render()
    json.loads(text)  # fail loudly if the writer ever produces invalid JSON
    OUT.write_text(text, encoding="utf-8")
    data = json.loads(text)
    print(f"wrote {OUT.relative_to(ROOT)}: {len(text):,} characters")
    for name, section in data.items():
        if isinstance(section, dict) and "used_by_app" in section:
            count = len(section.get("items", [])) or ""
            print(f"  {name:<20} used_by_app={str(section['used_by_app']):<5} {count}")


if __name__ == "__main__":
    main()
