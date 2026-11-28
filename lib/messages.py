"""Chat message and activity-log helpers.

Everything the bot says goes through here, so the /chat simulator and a real LINE
bot share one message log. Payload shapes follow docs/API.md section 2.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from lib import clock, db
from lib.types import DEMO_WORKER_ID

# Display names for the labels the app writes itself. Unknown labels are shown as typed.
LABELS_TH = {
    "Cash sales": "ขายเงินสด",
    "PromptPay sales": "ขายผ่านพร้อมเพย์",
    "Transfer sales": "ขายรับโอน",
    "Delivery income": "รายได้เดลิเวอรี่",
    "Ride-hailing app payouts": "รายได้จากแอปเรียกรถ",
    "Delivery app payouts": "รายได้จากแอปเดลิเวอรี่",
    "Courier app payouts": "รายได้จากแอปส่งพัสดุ",
    "Tutoring": "สอนพิเศษ",
    # Expense categories
    "Ingredients": "วัตถุดิบ",
    "Stall rent": "ค่าเช่าที่",
    "Fuel": "ค่าน้ำมัน",
    "Utilities": "ค่าน้ำค่าไฟ",
    "Wages": "ค่าแรง",
    "Packaging": "บรรจุภัณฑ์",
    "Equipment": "อุปกรณ์",
    "Fees": "ค่าธรรมเนียม",
    "Other expenses": "รายจ่ายอื่น ๆ",
}

TIER_LABELS = {
    "bank_verified": {"th": "ยืนยันด้วยเงินเข้าบัญชี", "en": "Bank-verified"},
    "payment_verified": {"th": "ยืนยันด้วยข้อมูลการรับเงิน", "en": "Payment-verified"},
    "platform_reported": {"th": "แพลตฟอร์มรายงาน", "en": "Platform-reported"},
    "confirmed_estimate": {"th": "ประมาณการที่ยืนยันแล้ว", "en": "Confirmed estimate"},
    "self_declared": {"th": "แจ้งเอง", "en": "Self-declared"},
    "flagged": {"th": "อาจมีปัญหา ไม่นับรวม", "en": "Possible issue, not counted"},
}

FLAG_REASONS = {
    "possible_edit": {
        "th": "ไฟล์อาจถูกแก้ไขหลังจากบันทึกจากแอป",
        "en": "the file may have been edited after it left the app",
    },
    "total_mismatch": {
        "th": "ยอดรวมที่พิมพ์ไว้ไม่ตรงกับผลรวมของรายการ",
        "en": "the printed total does not match the sum of the items",
    },
    "duplicate": {
        "th": "ดูเหมือนเป็นเอกสารเดียวกับที่ส่งมาแล้ว",
        "en": "it looks like a document that was already sent",
    },
    "date_mismatch": {
        "th": "มีวันที่อยู่นอกช่วงเวลาของเอกสาร",
        "en": "a date falls outside the document's period",
    },
}


def B(th: str, en: str) -> dict:
    """A bilingual text value."""
    return {"th": th, "en": en}


def money(amount: int) -> str:
    return f"฿{int(amount):,}"


def label_b(label: str) -> dict:
    return B(LABELS_TH.get(label, label), label)


def quick(th: str, en: str, action: str) -> dict:
    return {"label": B(th, en), "action": action}


def post(
    session: Session,
    sender: str,
    kind: str,
    payload: dict,
    worker_id: str = DEMO_WORKER_ID,
) -> db.ChatMessage:
    message = db.ChatMessage(
        worker_id=worker_id,
        sender=sender,
        kind=kind,
        payload=payload,
        created_at=clock.now_iso(session),
    )
    session.add(message)
    session.flush()
    return message


def text(
    session: Session,
    th: str,
    en: str,
    quick_replies: Optional[list[dict]] = None,
    worker_id: str = DEMO_WORKER_ID,
) -> db.ChatMessage:
    payload: dict = {"text": B(th, en)}
    if quick_replies:
        payload["quick_replies"] = quick_replies
    return post(session, "bot", "text", payload, worker_id)


def status(
    session: Session, th: str, en: str, state: str = "working", worker_id: str = DEMO_WORKER_ID
) -> db.ChatMessage:
    return post(session, "bot", "status", {"text": B(th, en), "state": state}, worker_id)


def card(
    session: Session,
    *,
    title: dict,
    rows: list[dict],
    subtitle: Optional[dict] = None,
    total: Optional[dict] = None,
    note: Optional[dict] = None,
    buttons: Optional[list[dict]] = None,
    extra: Optional[dict] = None,
    worker_id: str = DEMO_WORKER_ID,
) -> db.ChatMessage:
    payload: dict = {"title": title, "rows": rows, "buttons": buttons or []}
    if subtitle:
        payload["subtitle"] = subtitle
    if total:
        payload["total"] = total
    if note:
        payload["note"] = note
    if extra:
        payload.update(extra)
    return post(session, "bot", "card", payload, worker_id)


def user_text(session: Session, body: str, worker_id: str = DEMO_WORKER_ID) -> db.ChatMessage:
    return post(session, "user", "text", {"text": body}, worker_id)


def log(
    session: Session, kind: str, th: str, en: str, worker_id: str = DEMO_WORKER_ID, **extra
) -> db.ActivityLog:
    """Record an automatic action so the owner can see everything the app did."""
    entry = db.ActivityLog(
        worker_id=worker_id,
        kind=kind,
        detail={"th": th, "en": en, **extra},
        created_at=clock.now_iso(session),
    )
    session.add(entry)
    session.flush()
    return entry


def message_to_dict(message: db.ChatMessage) -> dict:
    return {
        "id": message.id,
        "sender": message.sender,
        "kind": message.kind,
        "payload": message.payload,
        "created_at": message.created_at,
    }
