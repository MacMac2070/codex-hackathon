"""Passport summary text.

STUB (checkpoint 1): signature is final, body is a placeholder that the AI and
evidence workstream replaces.
"""
from __future__ import annotations


def generate_summary(data: dict) -> dict:
    """`data` is `{"summary": {...numbers...}, "months": [...]}`. Returns `{"th", "en"}`.

    Two or three plain sentences from the structured data only; no new numbers.
    """
    s = data.get("summary", {})
    months = s.get("months_covered", 0)
    pct = round(float(s.get("verified_share", 0)) * 100)
    avg = f"{int(s.get('avg_monthly_income_thb', 0)):,}"
    return {
        "th": f"มีข้อมูลรายได้ {months} เดือน เฉลี่ยเดือนละ {avg} บาท ยืนยันแล้ว {pct}%",
        "en": f"{months} months of income on record, averaging {avg} baht a month. {pct}% is verified.",
    }
