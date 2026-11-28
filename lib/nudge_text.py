"""Wording for proactive nudges.

`generate_nudge_text(type, data)` returns `{"th", "en"}`: one or two friendly,
neutral sentences about the owner's own records. Fixed templates exist for all
nine nudge types and work with no key. With a key the model may smooth the
wording, under the same number check as the Passport summary.

Rules the wording keeps to:
- it never recommends borrowing or any financial product, and never pressures;
- it uses no number that is not in `data`;
- a flag is described as a possible issue, never as something the owner did.

Data keys per type:
- missing_evidence: label, amount_thb, period_end, statement_covered (bool)
- flagged_line: label, amount_thb, flags
- link_viewed: recipient_name, viewed_at_bkk ("HH:MM")
- link_expiring: recipient_name, days_left
- income_change: latest_month, latest_thb, average_thb, percent_below
- weekly_brief: week_total_thb, by_source ([{label, amount_thb}]), verified_share_pct, needs_you (int)
- daily_checkin: usual_thb
- missing_day: date, usual_thb
- loan_readiness: percent, top_tip ({th, en})
"""
from __future__ import annotations

from datetime import date
from typing import Callable

from lib import i18n
from lib.summary import polish_with_model

_EN_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
_TH_MONTHS = ["มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"]
_TH_MONTHS_SHORT = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]

#: Words the model may not introduce. The fixed templates never use them.
BANNED_TERMS = (
    "borrow", "loan", "credit card", "overdraft", "apply for", "insurance", "invest",
    "กู้", "สินเชื่อ", "บัตรเครดิต", "ผ่อน", "ประกัน", "ลงทุน",
)

_FLAG_REASONS = {
    "possible_edit": ("ไฟล์อาจถูกบันทึกซ้ำหรือแก้ไขหลังจากสร้าง", "the file may have been re-saved or changed after it was created"),
    "duplicate": ("ดูคล้ายกับอีกรายการหนึ่งที่มีอยู่แล้ว", "it looks like the same income as another line"),
    "date_mismatch": ("วันที่ไม่ตรงกับช่วงเวลาของเอกสาร", "its dates do not match the period of the document"),
    "total_mismatch": ("ยอดย่อยรวมกันไม่เท่ากับยอดรวมที่แสดง", "the items do not add up to the printed total"),
}


def _baht(value) -> str:
    try:
        return f"{int(round(float(value))):,}"
    except (TypeError, ValueError):
        return "0"


def _whole(value) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return 0


def _text(value, fallback: str = "") -> str:
    return str(value).strip() if value not in (None, "") else fallback


def _day(iso) -> tuple[str, str]:
    """'2026-09-30' -> ('30 ก.ย.', '30 September'). The year is left out on purpose:
    a Buddhist Era year would be a number that is not in the data."""
    try:
        d = date.fromisoformat(str(iso))
    except ValueError:
        return _text(iso), _text(iso)
    return f"{d.day} {_TH_MONTHS_SHORT[d.month - 1]}", f"{d.day} {_EN_MONTHS[d.month - 1]}"


def _month(value) -> tuple[str, str]:
    """'2026-10' -> ('เดือนตุลาคม', 'October')."""
    try:
        month = int(str(value).split("-")[1])
        return f"เดือน{_TH_MONTHS[month - 1]}", _EN_MONTHS[month - 1]
    except (IndexError, ValueError):
        return _text(value), _text(value)


def _missing_evidence(data: dict) -> dict:
    label = _text(data.get("label"), "income")
    label_th = i18n.DATA_NAMES_TH.get(label, label)
    amount = _baht(data.get("amount_thb"))
    day_th, day_en = _day(data.get("period_end"))
    if data.get("statement_covered"):
        return {
            "th": f"เราดูรายการเดินบัญชีแล้ว ยังไม่พบเงินเข้าที่ตรงกับ \"{label_th}\" ({amount} บาท สิ้นงวด {day_th}) "
                  "เงินก้อนนี้เข้าอีกบัญชีหนึ่งหรือเปล่า",
            "en": f"We looked through your statement and found no deposit matching \"{label}\" "
                  f"({amount} baht, period ending {day_en}). Did it go to another account?",
        }
    return {
        "th": f"ยังไม่พบเงินเข้าที่ตรงกับ \"{label_th}\" ({amount} บาท สิ้นงวด {day_th}) "
              f"หากสะดวก ส่งรายการเดินบัญชีที่ครอบคลุมช่วงหลังวันที่ {day_th} มาได้เลย แล้วเราจะตรวจให้",
        "en": f"We have not found a bank deposit matching \"{label}\" ({amount} baht, period ending {day_en}) yet. "
              f"If you send the statement covering the days after {day_en}, we can check it for you.",
    }


def _flagged_line(data: dict) -> dict:
    label = _text(data.get("label"), "income")
    label_th = i18n.DATA_NAMES_TH.get(label, label)
    amount = _baht(data.get("amount_thb"))
    reasons = [_FLAG_REASONS[flag] for flag in (data.get("flags") or []) if flag in _FLAG_REASONS]
    if reasons:
        why_th = " และ".join(th for th, _ in reasons)
        why_en = " and ".join(en for _, en in reasons)
    else:
        why_th, why_en = "ควรตรวจดูอีกครั้ง", "it needs a quick look"
    return {
        "th": f"รายการ \"{label_th}\" ({amount} บาท) ยังไม่ถูกนับรวม เพราะ{why_th} "
              "นี่เป็นเพียงข้อสังเกต ไม่ใช่ข้อสรุป คุณเปิดดูและแก้ไขได้ทุกเมื่อ",
        "en": f"\"{label}\" ({amount} baht) is not counted for now because {why_en}. "
              "This is only a possible issue, not a conclusion, and you can review it at any time.",
    }


def _link_viewed(data: dict) -> dict:
    who = _text(data.get("recipient_name"), "The recipient")
    who_th = _text(data.get("recipient_name"), "ผู้รับ")
    at = _text(data.get("viewed_at_bkk"))
    when_th = f"เมื่อเวลา {at} น." if at else "แล้ว"
    when_en = f" at {at}" if at else ""
    return {
        "th": f"{who_th} เปิดดู Passport ของคุณ{when_th} คุณดูประวัติการเปิดทั้งหมดหรือปิดลิงก์ได้ที่หน้าการแชร์",
        "en": f"{who} opened your Passport link{when_en}. You can see every view, or turn the link off, on the sharing page.",
    }


def _link_expiring(data: dict) -> dict:
    who = _text(data.get("recipient_name"), "your recipient")
    who_th = _text(data.get("recipient_name"), "ผู้รับ")
    days = _whole(data.get("days_left"))
    if days <= 0:
        when_th, when_en = "จะหมดอายุวันนี้", "expires today"
    elif days == 1:
        when_th, when_en = f"จะหมดอายุในอีก {days} วัน", f"expires in {days} day"
    else:
        when_th, when_en = f"จะหมดอายุในอีก {days} วัน", f"expires in {days} days"
    return {
        "th": f"ลิงก์ Passport ที่แชร์ให้ {who_th} {when_th} คุณจะต่ออายุหรือปล่อยให้หมดอายุก็ได้ ตามสะดวก",
        "en": f"Your Passport link for {who} {when_en}. You can extend it or let it end, whichever suits you.",
    }


def _income_change(data: dict) -> dict:
    month_th, month_en = _month(data.get("latest_month"))
    latest = _baht(data.get("latest_thb"))
    average = _baht(data.get("average_thb"))
    percent = _whole(data.get("percent_below"))
    return {
        "th": f"รายได้ที่บันทึกไว้ของ{month_th}คือ {latest} บาท ต่ำกว่าปกติ ({average} บาท) ราว {percent}% "
              "หากยังมีรายได้ที่ไม่ได้บันทึก เพิ่มได้ทุกเมื่อ",
        "en": f"Your recorded income for {month_en} is {latest} baht, about {percent}% below your usual {average} baht. "
              "If something is missing, you can add it at any time.",
    }


def _weekly_brief(data: dict) -> dict:
    total = _whole(data.get("week_total_thb"))
    needs = _whole(data.get("needs_you"))
    percent = _whole(data.get("verified_share_pct"))
    if needs <= 0:
        needs_th, needs_en = "ไม่มีรายการที่ต้องให้คุณดู", "nothing needs your attention"
    elif needs == 1:
        needs_th, needs_en = f"มี {needs} รายการที่รอให้คุณดู", f"{needs} item is waiting for you"
    else:
        needs_th, needs_en = f"มี {needs} รายการที่รอให้คุณดู", f"{needs} items are waiting for you"
    if total <= 0:
        return {
            "th": f"สัปดาห์นี้ยังไม่มีรายได้ที่บันทึกไว้ และ{needs_th} ส่งสลิปหรือภาพหน้าจอมาได้ทุกเมื่อ",
            "en": f"No income is recorded for this week yet, and {needs_en}. You can send a slip or a screenshot at any time.",
        }
    sources = [
        (_text(item.get("label"), "income"), _baht(item.get("amount_thb")))
        for item in (data.get("by_source") or [])
        if isinstance(item, dict)
    ]
    detail_th = " (" + ", ".join(f"{label} {amount}" for label, amount in sources) + ")" if sources else ""
    detail_en = detail_th
    return {
        "th": f"สัปดาห์นี้บันทึกรายได้ {total:,} บาท{detail_th} ยืนยันแล้ว {percent}% และ{needs_th}",
        "en": f"This week you recorded {total:,} baht{detail_en}. {percent}% is verified, and {needs_en}.",
    }


def _daily_checkin(data: dict) -> dict:
    usual = _whole(data.get("usual_thb"))
    if usual <= 0:
        return {
            "th": "วันนี้เป็นอย่างไรบ้าง แตะครั้งเดียวก็บันทึกรายได้ของวันนี้ได้",
            "en": "How was today? One tap is enough to record today's income.",
        }
    return {
        "th": f"วันนี้เป็นอย่างไรบ้าง ปกติคุณมีรายได้ราววันละ {usual:,} บาท แตะครั้งเดียวก็บันทึกได้",
        "en": f"How was today? A usual day for you is about {usual:,} baht, and one tap is enough to record it.",
    }


def _missing_day(data: dict) -> dict:
    day_th, day_en = _day(data.get("date"))
    usual = _whole(data.get("usual_thb"))
    if usual <= 0:
        return {
            "th": f"วันที่ {day_th} ยังไม่มีรายได้ที่บันทึกไว้ ถ้าวันนั้นทำงาน แตะเพื่อบันทึกได้ หรือข้ามไปได้เลยถ้าเป็นวันหยุด",
            "en": f"Nothing is recorded for {day_en}. If you worked that day you can add it with one tap, or skip this if it was a day off.",
        }
    return {
        "th": f"วันที่ {day_th} ยังไม่มีรายได้ที่บันทึกไว้ ถ้าวันนั้นทำงาน ปกติอยู่ที่ราว {usual:,} บาท "
              "แตะเพื่อบันทึก หรือข้ามไปได้เลยถ้าเป็นวันหยุด",
        "en": f"Nothing is recorded for {day_en}. If you worked that day, a usual day is about {usual:,} baht: "
              "add it with one tap, or skip this if it was a day off.",
    }


def _loan_readiness(data: dict) -> dict:
    percent = _whole(data.get("percent"))
    tip = data.get("top_tip") if isinstance(data.get("top_tip"), dict) else {}
    tip_th = _text(tip.get("th")).rstrip(". ")
    tip_en = _text(tip.get("en")).rstrip(". ")
    th = f"รายการเตรียมความพร้อมของคุณครบแล้ว {percent}%"
    en = f"Your readiness checklist is now {percent}% complete."
    if tip_th:
        th += f" ขั้นต่อไปที่ทำได้เมื่อสะดวก: {tip_th}"
    if tip_en:
        en += f" A next step you could take when it suits you: {tip_en}."
    return {"th": th, "en": en}


_TEMPLATES: dict[str, Callable[[dict], dict]] = {
    "missing_evidence": _missing_evidence,
    "flagged_line": _flagged_line,
    "link_viewed": _link_viewed,
    "link_expiring": _link_expiring,
    "income_change": _income_change,
    "weekly_brief": _weekly_brief,
    "daily_checkin": _daily_checkin,
    "missing_day": _missing_day,
    "loan_readiness": _loan_readiness,
}
NUDGE_TYPES = tuple(_TEMPLATES)


def nudge_template(type: str, data: dict) -> dict:
    """The fixed-wording text for one nudge. Raises ValueError for an unknown type."""
    if type not in _TEMPLATES:
        raise ValueError(f"unknown nudge type: {type!r}")
    return _TEMPLATES[type](data or {})


def generate_nudge_text(type: str, data: dict) -> dict:
    """Text for one nudge as `{"th", "en"}`. Unknown type raises ValueError.

    The fixed template is always the starting point. With a key the model may
    smooth it; if its text adds a number, drops one, or mentions borrowing or a
    financial product, the template is used instead.
    """
    template = nudge_template(type, data)
    return polish_with_model(template, data or {}, "nudge.md", banned=BANNED_TERMS, extra={"type": type})
