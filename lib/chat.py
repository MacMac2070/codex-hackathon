"""The chat front door: one handler for the /chat simulator and the real LINE webhook.

Design rules (see PLAN.md):
- The owner should rarely have to type. Most replies are one tap.
- AI only reads and words things. Recording, tiers and totals are plain code.
- Anything that shares data goes through an approval card. Only a tap on that
  card's button can run it; typed text and model output never can.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from lib import capture, clock, config, db, matching, messages, parser, pipeline, share
from lib import passport as passport_lib
from lib import readiness as readiness_lib
from lib.messages import B, money, quick
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.chat")

APPROVAL_TTL_MINUTES = 10
CONFIRM_BELOW = 0.7  # below this the bot asks before recording
MAX_TEXT = 500
DEFAULT_SHARE_DAYS = 30


class ChatError(Exception):
    """A problem the API should report to the caller with a status code."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


# --- Small helpers ----------------------------------------------------------


def _worker(session: Session, worker_id: str) -> db.Worker:
    return db.ensure_demo_worker(session) if worker_id == DEMO_WORKER_ID else session.get(db.Worker, worker_id)


def is_consented(session: Session, worker_id: str = DEMO_WORKER_ID) -> bool:
    return bool(_worker(session, worker_id).consented_at)


def _day_phrase(day: str, today: date) -> dict:
    if day == today.isoformat():
        return B("วันนี้", "today")
    if day == (today - timedelta(days=1)).isoformat():
        return B("เมื่อวาน", "yesterday")
    return B(day, day)


def _pct(share_value: float) -> str:
    return f"{round(float(share_value) * 100)}%"


def main_quick_replies() -> list[dict]:
    # Five quick actions, like a LINE rich menu, so no feature is reachable only by
    # typing. Sharing is not here: it sits at the top of Settings and on the Passport
    # page, and the Passport card in the chat has its own "Share with a lender" button.
    # Keep in step with MENU in app/static/js/chat.js.
    return [
        quick("รับเงิน", "Take payment", "charge_start"),
        quick("สรุปยอด", "Summary", "summary"),
        quick("ดูพาสปอร์ต", "Passport", "open_passport"),
        quick("ความพร้อม", "Readiness", "readiness"),
        quick("ใบสรุปรายได้", "Statements", "statement"),
    ]


# --- Consent ----------------------------------------------------------------


def send_consent_request(session: Session, worker_id: str = DEMO_WORKER_ID) -> None:
    messages.text(
        session,
        "สวัสดี ฉันคือ ตั้งตัว AI ผู้ช่วยบันทึกรายได้ของคุณ\n\n"
        "ก่อนเริ่ม ขอความยินยอมจากคุณ: ฉันจะเก็บรายได้ที่คุณบันทึกและเอกสารที่คุณส่งมา "
        "เพื่อจัดทำ Financial Passport ของคุณเท่านั้น จะแชร์ให้ผู้อื่นก็ต่อเมื่อคุณกดยืนยันทุกครั้ง "
        "และคุณถอนความยินยอมได้ตลอดเวลา\n\n(ต้นแบบ ใช้ข้อมูลสมมติ ไม่ใช่การตัดสินใจให้สินเชื่อ)",
        "Hello, I am TangTua AI, your income assistant.\n\n"
        "Before we start, I need your consent: I will keep the income you record and the documents "
        "you send, only to build your Financial Passport. Nothing is shared with anyone unless you "
        "tap Yes each time, and you can withdraw consent at any time.\n\n"
        "(Prototype, synthetic data, not a credit decision.)",
        [quick("ยินยอม", "Agree", "consent_agree")],
        worker_id,
    )


def _agree(session: Session, worker_id: str) -> None:
    worker = _worker(session, worker_id)
    if not worker.consented_at:
        worker.consented_at = clock.now_iso(session)
        session.flush()
        messages.log(session, "consent_given", "คุณให้ความยินยอมในการใช้ข้อมูล", "You gave consent to use your data", worker_id)
    messages.text(
        session,
        "ขอบคุณ บันทึกความยินยอมแล้ว\n\nให้ฉันทักหาคุณก่อนได้ไหม เช่น ถามยอดขายตอนเย็นและส่งสรุปประจำสัปดาห์ "
        "หยุดหรือพักได้ทุกเมื่อ",
        "Thank you, your consent is recorded.\n\nMay I message you first, for an evening check-in and a "
        "weekly summary? You can pause or stop at any time.",
        [quick("ได้เลย", "Yes, please", "contact_yes"), quick("ยังก่อน", "Not now", "contact_no")],
        worker_id,
    )


def _contact_answer(session: Session, worker_id: str, allow: bool) -> None:
    worker = _worker(session, worker_id)
    worker.contact_consent_at = clock.now_iso(session) if allow else None
    worker.paused_until = None
    session.flush()
    messages.log(
        session,
        "contact_consent",
        "อนุญาตให้ทักก่อนได้" if allow else "ไม่อนุญาตให้ทักก่อน",
        "Allowed proactive messages" if allow else "Did not allow proactive messages",
        worker_id,
    )
    first = (
        B("ได้เลย ฉันจะทักเฉพาะเมื่อมีเรื่องที่ต้องการคุณจริง ๆ", "Great. I will only message when something needs you.")
        if allow
        else B("ไม่เป็นไร ฉันจะรอให้คุณทักมาก่อน", "No problem. I will wait for you to message first.")
    )
    messages.text(
        session,
        first["th"]
        + "\n\nส่งรายการเดินบัญชี (PDF หรือ CSV) หรือภาพหน้าจอรายได้จากแอปมาที่นี่ได้เลย "
        "หรือพิมพ์ยอดขาย เช่น “ขายได้ 1,200”",
        first["en"]
        + "\n\nSend bank statements (PDF or CSV) or earnings screenshots here. "
        "Or just tell me your sales, for example “sold 1,200”.",
        main_quick_replies(),
        worker_id,
    )


# --- Cards ------------------------------------------------------------------


def attention_items(session: Session, worker_id: str = DEMO_WORKER_ID) -> dict:
    """What is waiting for the owner."""
    lines = session.query(db.IncomeLine).filter_by(worker_id=worker_id).all()
    return {
        "flagged": sum(1 for line in lines if line.tier == "flagged"),
        "unverified": sum(1 for line in lines if line.tier == "platform_reported"),
    }


def attention_text(items: dict) -> Optional[dict]:
    flagged, unverified = items["flagged"], items["unverified"]
    if not flagged and not unverified:
        return None
    th, en = [], []
    if flagged:
        th.append(f"{flagged} รายการอาจมีปัญหาและไม่ถูกนับรวม")
        en.append(f"{flagged} line{'s' if flagged != 1 else ''} with a possible issue, not counted")
    if unverified:
        th.append(f"{unverified} รายการยังไม่ได้ยืนยันกับเงินเข้าบัญชี")
        en.append(f"{unverified} line{'s' if unverified != 1 else ''} not yet matched to a bank deposit")
    return B("ต้องการคุณ: " + " และ ".join(th), "Needs you: " + " and ".join(en))


def summary_card(session: Session, worker_id: str = DEMO_WORKER_ID) -> db.ChatMessage:
    """Money in, out and net: today, the last seven days and the month so far."""
    from lib import ledger

    figures = ledger.snapshot(session, worker_id)
    today, week, month = figures["today"], figures["last_7_days"], figures["month_to_date"]
    passport = passport_lib.build_passport(session, worker_id)
    rows = [
        {"label": B("เงินเข้าวันนี้", "Money in today"), "value": money(today["in_thb"])},
        {"label": B("เงินออกวันนี้", "Money out today"), "value": money(today["out_thb"])},
        {"label": B("คงเหลือวันนี้", "Net today"), "value": money(today["net_thb"])},
        {"label": B("เงินเข้า 7 วัน", "In, last 7 days"), "value": money(week["in_thb"])},
        {"label": B("เงินออก 7 วัน", "Out, last 7 days"), "value": money(week["out_thb"])},
        {"label": B("คงเหลือเดือนนี้", "Net this month so far"), "value": money(month["net_thb"])},
        {"label": B("รายได้ที่ยืนยันแล้ว (ทั้งหมด)", "Income verified (all time)"), "value": _pct(passport["summary"]["verified_share"])},
    ]
    notes_th = ["เงินออกคือรายจ่ายที่คุณแจ้งเอง คงเหลือจึงเป็นตัวเลขสำหรับคุณ ไม่ใช่กำไรที่ยืนยันแล้ว"]
    notes_en = ["Money out is what you have told me, so net is your own working figure, not verified profit."]
    attention = attention_text(attention_items(session, worker_id))
    if attention:
        notes_th.append(attention["th"])
        notes_en.append(attention["en"])
    return messages.card(
        session,
        title=B("สรุปเงินเข้าออก", "Money summary"),
        subtitle=B("วันนี้ 7 วันล่าสุด และเดือนนี้", "Today, the last 7 days and this month"),
        rows=rows,
        total={"label": B("คงเหลือ 7 วัน", "Net, last 7 days"), "value": money(week["net_thb"])},
        note=B("\n".join(notes_th), "\n".join(notes_en)),
        buttons=[
            {"label": B("ดูเงินเข้าออกทั้งหมด", "Open the ledger"), "url": "/ledger"},
            {"label": B("เปิดพาสปอร์ต", "Open Passport"), "url": "/passport"},
        ],
        worker_id=worker_id,
    )


def passport_card(session: Session, worker_id: str = DEMO_WORKER_ID, updated: bool = False) -> db.ChatMessage:
    passport = passport_lib.build_passport(session, worker_id)
    summary = passport["summary"]
    items = attention_items(session, worker_id)
    rows = [
        {"label": B("รายได้เฉลี่ยต่อเดือน", "Average monthly income"), "value": money(summary["avg_monthly_income_thb"])},
        {"label": B("ประวัติรายได้", "History"), "value": f"{summary['months_covered']} months"},
        {"label": B("ยืนยันแล้ว", "Verified"), "value": _pct(summary["verified_share"])},
    ]
    rows[1]["value_b"] = B(f"{summary['months_covered']} เดือน", f"{summary['months_covered']} months")
    if summary["flagged_count"]:
        rows.append(
            {
                "label": B("อาจมีปัญหา (ไม่นับรวม)", "Possible issue (not counted)"),
                "value": str(summary["flagged_count"]),
                "tier": "flagged",
            }
        )
    buttons = [{"label": B("เปิดพาสปอร์ต", "Open Passport"), "url": "/passport"}]
    if items["flagged"] or items["unverified"]:
        buttons.append({"label": B("ตรวจรายการ", "Review"), "url": "/review"})
    buttons.append({"label": B("แชร์ให้ผู้ให้กู้", "Share with a lender"), "action": "share_start"})
    return messages.card(
        session,
        title=B("อัปเดต Financial Passport แล้ว", "Financial Passport updated") if updated else B("Financial Passport ของคุณ", "Your Financial Passport"),
        subtitle=summary["summary_text"],
        rows=rows,
        note=attention_text(items),
        buttons=buttons,
        worker_id=worker_id,
    )


def readiness_card(session: Session, worker_id: str = DEMO_WORKER_ID) -> db.ChatMessage:
    result = readiness_lib.compute_readiness(passport_lib.build_passport(session, worker_id))
    rows = [
        {"label": item["label"], "value": "✓" if item["met"] else "…", "value_b": item["detail"]}
        for item in result["items"]
    ]
    tip = result["top_tip"]
    return messages.card(
        session,
        title=B(f"บันทึกของคุณครบถ้วน {result['percent']}%", f"Your record is {result['percent']}% complete"),
        subtitle=B("เทียบกับสิ่งที่ผู้ให้กู้มักขอดู", "Measured against what lenders usually ask for"),
        rows=rows,
        note=B(
            f"ขั้นต่อไป: {tip['th']}\n{result['disclaimer']['th']}",
            f"Next step: {tip['en']}\n{result['disclaimer']['en']}",
        ),
        buttons=[{"label": B("เปิดพาสปอร์ต", "Open Passport"), "url": "/passport"}],
        worker_id=worker_id,
    )


def statements_card(session: Session, worker_id: str = DEMO_WORKER_ID) -> db.ChatMessage:
    passport = passport_lib.build_passport(session, worker_id)
    months = [m for m in passport["months"] if not m.get("in_progress")][-3:]
    if not months:
        return messages.text(
            session,
            "ยังไม่มีเดือนที่ครบสำหรับออกใบสรุปรายได้ บันทึกรายได้ต่อไปอีกสักหน่อย",
            "There is no complete month to make a statement from yet. Keep recording a little longer.",
            main_quick_replies(),
            worker_id,
        )
    return messages.card(
        session,
        title=B("ใบสรุปรายได้รายเดือน (PDF)", "Monthly income statements (PDF)"),
        rows=[{"label": B(m["month"], m["month"]), "value": money(m["counted_thb"])} for m in months],
        buttons=[
            {"label": B(f"เปิด {m['month']}", f"Open {m['month']}"), "url": f"/api/statement/{m['month']}.pdf"}
            for m in months
        ],
        worker_id=worker_id,
    )


def help_message(session: Session, worker_id: str = DEMO_WORKER_ID, unknown: bool = False) -> None:
    lead = (
        B("ขอโทษ ฉันยังไม่เข้าใจข้อความนี้", "Sorry, I did not understand that.")
        if unknown
        else B("ฉันช่วยได้ดังนี้", "Here is what I can do.")
    )
    # Voice notes only work with the optional AI key, so they are offered only then.
    voice = (
        B("• หรือส่งข้อความเสียง เช่น “วันนี้ขายได้ 850”\n", "• Or send a voice note, for example “sold 850 today”\n")
        if config.llm_enabled()
        else B("", "")
    )
    messages.text(
        session,
        lead["th"] + "\n• พิมพ์ยอดขาย เช่น “ขายได้ 1,200” แล้วฉันจะบันทึกให้\n" + voice["th"]
        + "• ส่งรายการเดินบัญชีหรือภาพหน้าจอรายได้ ฉันจะอ่านและจับคู่ให้เอง\n"
        "• แตะ “รับเงิน” เพื่อสร้างคิวอาร์ให้ลูกค้าจ่าย แล้วรายได้จะถูกบันทึกเอง\n"
        "• แตะ “ความพร้อม” เพื่อดูว่าบันทึกของคุณพร้อมขอสินเชื่อแค่ไหน\n"
        "• แตะ “ใบสรุปรายได้” เพื่อเปิดรายงานรายเดือนแบบ PDF\n"
        "• แตะ “แชร์ให้ผู้ให้กู้” แล้วกด “ดูแบบที่ผู้ให้กู้เห็น” เพื่อดูสินเชื่อที่เหมาะและเครื่องคิดดอกเบี้ยที่แท้จริง",
        lead["en"] + "\n• Type your sales, for example “sold 1,200”, and I will record it\n" + voice["en"]
        + "• Send a bank statement or an earnings screenshot and I will read and match it\n"
        "• Tap “Take payment” for a QR code the customer pays; the income records itself\n"
        "• Tap “Readiness” to see how ready your record is for a loan\n"
        "• Tap “Statements” for a monthly income report as a PDF\n"
        "• Tap “Share with a lender”, then “See what the lender sees”, for matching loans and a true-cost calculator",
        main_quick_replies(),
        worker_id,
    )


# --- Recording income -------------------------------------------------------


DUPLICATE_WINDOW_SECONDS = 120
_CONFIRM_LABELS = {"cash": capture.CASH_LABEL, "transfer": "Transfer sales", "delivery": "Delivery income"}


def _same_message_just_recorded(
    session: Session, worker_id: str, amount: int, day: str, raw_text: Optional[str]
) -> Optional[db.IncomeLine]:
    """The same figure for the same day, recorded moments ago: a double tap or a
    message delivered twice, not a second sale."""
    cutoff = clock.iso(clock.now(session) - timedelta(seconds=DUPLICATE_WINDOW_SECONDS))
    return (
        session.query(db.IncomeLine)
        .filter(
            db.IncomeLine.worker_id == worker_id,
            db.IncomeLine.source_type == "self_declared",
            db.IncomeLine.earned_on == day,
            db.IncomeLine.amount_thb == amount,
            db.IncomeLine.raw_text == raw_text,
            db.IncomeLine.created_at >= cutoff,
        )
        .first()
    )


def _record_income(
    session: Session, worker_id: str, amount: int, day: str, label: str, raw_text: Optional[str]
) -> Optional[db.IncomeLine]:
    if _same_message_just_recorded(session, worker_id, amount, day, raw_text):
        messages.text(
            session,
            f"รายการ {money(amount)} นี้เพิ่งบันทึกไปแล้ว ฉันจึงไม่บันทึกซ้ำ ถ้าเป็นยอดขายอีกรอบ พิมพ์บอกอีกครั้งได้ในอีกสักครู่",
            f"I recorded this {money(amount)} a moment ago, so I have not added it twice. If it is a second sale, tell me again in a minute.",
            main_quick_replies(),
            worker_id,
        )
        return None
    replaced = 0
    if label == capture.CASH_LABEL:
        # A typed figure is better than the one-tap estimate for the same day: it
        # replaces the estimate instead of being added on top of it.
        for estimate in capture.cash_recorded_on(session, date.fromisoformat(day), worker_id):
            if estimate.source_type == "checkin":
                replaced += estimate.amount_thb
                session.delete(estimate)
        session.flush()
    line = pipeline.add_income_line(
        session,
        label=label,
        amount_thb=amount,
        earned_on=day,
        source_type="self_declared",
        source_name="Self-declared",
        raw_text=raw_text,
        worker_id=worker_id,
    )
    today = clock.today_bkk(session)
    when = _day_phrase(day, today)
    name = messages.label_b(label)
    note_th = f" ใช้แทนยอดประมาณการ {money(replaced)} ของวันเดียวกัน" if replaced else ""
    note_en = f" It replaces the {money(replaced)} estimate for the same day." if replaced else ""
    messages.text(
        session,
        f"บันทึกแล้ว {money(amount)} · {name['th']} · {when['th']} (แจ้งเอง){note_th}",
        f"Recorded {money(amount)} · {name['en']} · {when['en']} (self-declared){note_en}",
        [quick("ยกเลิกรายการนี้", "Undo", f"undo:{line.id}"), quick("สรุปยอด", "Summary", "summary")],
        worker_id,
    )
    messages.log(
        session,
        "income_recorded",
        f"บันทึกรายได้ {money(amount)} จากข้อความของคุณ",
        f"Recorded income of {money(amount)} from your message",
        worker_id,
        line_id=line.id,
    )
    return line


def _income(session: Session, worker_id: str, parsed: parser.ParsedMessage) -> None:
    today = clock.today_bkk(session)
    day = parsed.date or today.isoformat()
    if day > today.isoformat():
        messages.text(
            session,
            "วันที่นี้ยังมาไม่ถึง ฉันจึงยังไม่ได้บันทึก ลองระบุวันที่อีกครั้ง",
            "That date is in the future, so I have not recorded it. Please give the date again.",
            None,
            worker_id,
        )
        return
    label = parsed.label or capture.CASH_LABEL
    if parsed.confidence < CONFIRM_BELOW:
        when = _day_phrase(day, today)
        messages.text(
            session,
            f"บันทึก {money(parsed.amount_thb)} เป็นยอดขายของ{when['th']}ใช่ไหม",
            f"Record {money(parsed.amount_thb)} as sales for {when['en']}?",
            [
                # The source travels with the button, so a transfer or delivery
                # figure is not recorded as cash when the owner confirms it.
                quick("ใช่ บันทึกเลย", "Yes, record it", f"income_confirm:{parsed.amount_thb}:{day}:{parsed.source_hint or 'cash'}"),
                quick("ไม่ใช่", "No", "income_cancel"),
            ],
            worker_id,
        )
        return
    _record_income(session, worker_id, parsed.amount_thb, day, label, parsed.raw_text)


def _expense(session: Session, worker_id: str, parsed: parser.ParsedMessage) -> None:
    """Record money out from a typed message such as "จ่ายค่าของ 300"."""
    from lib import ledger

    today = clock.today_bkk(session)
    day = parsed.date or today.isoformat()
    cutoff = clock.iso(clock.now(session) - timedelta(seconds=DUPLICATE_WINDOW_SECONDS))
    repeat = (
        session.query(db.Expense)
        .filter(
            db.Expense.worker_id == worker_id,
            db.Expense.spent_on == day,
            db.Expense.amount_thb == parsed.amount_thb,
            db.Expense.raw_text == parsed.raw_text,
            db.Expense.created_at >= cutoff,
        )
        .first()
    )
    if repeat is not None:
        messages.text(
            session,
            f"รายจ่าย {money(parsed.amount_thb)} นี้เพิ่งบันทึกไปแล้ว ฉันจึงไม่บันทึกซ้ำ",
            f"I recorded this {money(parsed.amount_thb)} expense a moment ago, so I have not added it twice.",
            main_quick_replies(),
            worker_id,
        )
        return
    try:
        expense = ledger.add_expense(session, amount_thb=parsed.amount_thb, spent_on=day, raw_text=parsed.raw_text, worker_id=worker_id)
    except ledger.LedgerError as exc:
        messages.text(session, str(exc), str(exc), None, worker_id)
        return
    when = _day_phrase(day, today)
    name = messages.label_b(expense.label)
    figures = ledger.snapshot(session, worker_id)["today"]
    messages.text(
        session,
        f"บันทึกรายจ่ายแล้ว {money(expense.amount_thb)} · {name['th']} · {when['th']}\n"
        f"วันนี้: เงินเข้า {money(figures['in_thb'])} เงินออก {money(figures['out_thb'])} คงเหลือ {money(figures['net_thb'])}",
        f"Recorded expense {money(expense.amount_thb)} · {name['en']} · {when['en']}\n"
        f"Today: in {money(figures['in_thb'])}, out {money(figures['out_thb'])}, net {money(figures['net_thb'])}",
        [quick("ยกเลิกรายการนี้", "Undo", f"undo_expense:{expense.id}"), quick("สรุปยอด", "Summary", "summary")],
        worker_id,
    )
    messages.log(
        session,
        "expense_recorded",
        f"บันทึกรายจ่าย {money(expense.amount_thb)} ({name['th']}) จากข้อความของคุณ",
        f"Recorded an expense of {money(expense.amount_thb)} ({name['en']}) from your message",
        worker_id,
        expense_id=expense.id,
    )


def _undo_expense(session: Session, worker_id: str, expense_id: str) -> None:
    from lib import ledger

    expense = ledger.remove_expense(session, expense_id, worker_id)
    if expense is None:
        messages.text(session, "ไม่พบรายจ่ายนี้ หรือยกเลิกไปแล้ว", "That expense was not found, or was already removed.", None, worker_id)
        return
    messages.text(
        session,
        f"ยกเลิกรายจ่าย {money(expense.amount_thb)} แล้ว",
        f"Removed the {money(expense.amount_thb)} expense.",
        main_quick_replies(),
        worker_id,
    )
    messages.log(session, "expense_removed", f"ยกเลิกรายจ่าย {money(expense.amount_thb)} ตามที่คุณขอ", f"Removed a {money(expense.amount_thb)} expense at your request", worker_id)


def _undo(session: Session, worker_id: str, line_id: str) -> None:
    line = session.get(db.IncomeLine, line_id)
    if line is None or line.worker_id != worker_id or line.source_type not in ("self_declared", "checkin"):
        messages.text(session, "ไม่พบรายการนี้ หรือยกเลิกไปแล้ว", "That entry was not found, or was already removed.", None, worker_id)
        return
    amount = line.amount_thb
    session.delete(line)
    session.flush()
    matching.run_verification(session, worker_id)
    messages.text(session, f"ยกเลิกรายการ {money(amount)} แล้ว", f"Removed the {money(amount)} entry.", main_quick_replies(), worker_id)
    messages.log(session, "income_removed", f"ยกเลิกรายการ {money(amount)} ตามที่คุณขอ", f"Removed a {money(amount)} entry at your request", worker_id)


def _checkin(session: Session, worker_id: str, level: str, day: Optional[date] = None) -> None:
    result = capture.checkin(session, level, day=day, worker_id=worker_id)
    amount = result["amount_thb"]
    if result["outcome"] == "kept_typed":
        messages.text(
            session,
            f"วันนี้คุณพิมพ์ยอดขายเงินสดไว้แล้ว {money(amount)} ฉันจึงใช้ตัวเลขนั้น ไม่บันทึกซ้ำ",
            f"You already typed cash sales of {money(amount)} for that day, so I am keeping that and not adding an estimate.",
            main_quick_replies(),
            worker_id,
        )
        return
    messages.text(
        session,
        f"บันทึกยอดขายเงินสดโดยประมาณ {money(amount)} แล้ว (ประมาณการที่คุณยืนยัน) ถ้าตัวเลขจริงต่างไป พิมพ์บอกได้เลย",
        f"Recorded estimated cash sales of {money(amount)} (a confirmed estimate). If the real figure differs, just type it.",
        [quick("ยกเลิกรายการนี้", "Undo", f"undo:{result['line'].id}"), quick("สรุปยอด", "Summary", "summary")],
        worker_id,
    )


# --- Taking a payment (QR through the payment gateway) ----------------------

CHARGE_PRESETS = (40, 60, 80, 120, 200)
_AWAITING_AMOUNT = "awaiting_charge_amount:"
AWAITING_AMOUNT_SECONDS = 180


def _ask_charge_amount(session: Session, worker_id: str) -> None:
    """Ask how much, with one-tap amounts. A typed number is taken as the amount."""
    key = _AWAITING_AMOUNT + worker_id
    until = clock.iso(clock.now(session) + timedelta(seconds=AWAITING_AMOUNT_SECONDS))
    row = session.get(db.Setting, key)
    if row is None:
        session.add(db.Setting(key=key, value=until))
    else:
        row.value = until
    session.flush()
    messages.text(
        session,
        "รับเงินเท่าไร แตะจำนวนเงิน หรือพิมพ์ตัวเลขได้เลย",
        "How much is the sale? Tap an amount, or just type the number.",
        [quick(money(amount), money(amount), f"charge:{amount}") for amount in CHARGE_PRESETS],
        worker_id,
    )


def _awaiting_charge_amount(session: Session, worker_id: str, clear: bool = True) -> bool:
    row = session.get(db.Setting, _AWAITING_AMOUNT + worker_id)
    if row is None:
        return False
    waiting = row.value > clock.now_iso(session)
    if clear:
        session.delete(row)
        session.flush()
    return waiting


def _take_payment(session: Session, worker_id: str, amount: int) -> None:
    from lib import payments  # imported here: payments imports capture and messages

    try:
        payments.request_payment(session, amount, worker_id)
    except payments.PaymentError as exc:
        raise ChatError(exc.status_code, exc.message) from exc


# --- Contact preferences ----------------------------------------------------


def _preference(session: Session, worker_id: str, what: str) -> None:
    worker = _worker(session, worker_id)
    now = clock.now(session)
    if what == "pause":
        worker.paused_until = clock.iso(now + timedelta(days=7))
        reply = B("พักการทักไว้ 7 วัน คุณยังพิมพ์หาฉันได้ตามปกติ", "Paused for 7 days. You can still message me as usual.")
    elif what == "resume":
        worker.paused_until = None
        if not worker.contact_consent_at:
            worker.contact_consent_at = clock.iso(now)
        reply = B("กลับมาทักตามปกติแล้ว", "Proactive messages are back on.")
    elif what == "stop":
        worker.contact_consent_at = None
        worker.paused_until = None
        reply = B("หยุดทักก่อนแล้ว ฉันจะตอบเฉพาะเมื่อคุณทักมา", "Stopped. I will only reply when you message me.")
    elif what == "less":
        worker.nudge_level = "less"
        reply = B("รับทราบ ฉันจะทักน้อยลง", "Understood. I will message less often.")
    else:
        worker.nudge_level = "more"
        reply = B("รับทราบ ฉันจะแจ้งเรื่องต่าง ๆ มากขึ้น", "Understood. I will tell you about more things.")
    session.flush()
    messages.text(session, reply["th"], reply["en"], main_quick_replies(), worker_id)
    messages.log(session, "contact_preference", f"เปลี่ยนการตั้งค่าการทัก: {what}", f"Changed message preference: {what}", worker_id)


# --- Sharing (approval cards) -----------------------------------------------

_SHARE_NAME_RE = re.compile(r"(?:share with|send to|แชร์ให้|ส่งให้)\s*(.+)$", re.IGNORECASE)


def _recipient_from(text: Optional[str]) -> str:
    if text:
        match = _SHARE_NAME_RE.search(text.strip())
        if match:
            name = re.sub(r"^(my|the)\s+", "", match.group(1).strip(), flags=re.IGNORECASE).strip(" .!?")
            if 1 <= len(name) <= 60:
                return name[0].upper() + name[1:] if name.isascii() else name
    return "Lender"


def request_share(
    session: Session,
    worker_id: str = DEMO_WORKER_ID,
    recipient_name: str = "Lender",
    days: int = DEFAULT_SHARE_DAYS,
) -> db.PendingAction:
    """Show an approval card. Nothing is shared until its Yes button is tapped."""
    now = clock.now(session)
    action = db.PendingAction(
        id=db.new_id("act"),
        worker_id=worker_id,
        action="share_create",
        params={"recipient_name": recipient_name, "expires_in_days": days},
        status="pending",
        expires_at=clock.iso(now + timedelta(minutes=APPROVAL_TTL_MINUTES)),
        created_at=clock.iso(now),
    )
    session.add(action)
    session.flush()
    messages.post(
        session,
        "bot",
        "approval",
        {
            "action_id": action.id,
            "title": B("แชร์ Financial Passport ไหม", "Share your Financial Passport?"),
            "rows": [
                {"label": B("แชร์ให้", "Share with"), "value": recipient_name},
                {
                    "label": B("สิ่งที่แชร์", "What is shared"),
                    "value": "Summary, income lines and their source trail",
                    "value_b": B("สรุป รายการรายได้ และที่มาของแต่ละรายการ", "Summary, income lines and their source trail"),
                },
                {
                    "label": B("สิ่งที่ไม่แชร์", "Not shared"),
                    "value": "Original files and full account numbers",
                    "value_b": B("ไฟล์ต้นฉบับ และเลขบัญชีเต็ม", "Original files and full account numbers"),
                },
                {
                    "label": B("ระยะเวลา", "For how long"),
                    "value": f"{days} days, revocable any time",
                    "value_b": B(f"{days} วัน ยกเลิกได้ทุกเมื่อ", f"{days} days, revocable any time"),
                },
            ],
            "expires_at": action.expires_at,
            "status": "pending",
            "buttons": [
                {"label": B("ยืนยัน แชร์เลย", "Yes, share"), "decision": "yes"},
                {"label": B("ยังก่อน", "Not now"), "decision": "no"},
            ],
        },
        worker_id,
    )
    return action


def _start_share(session: Session, worker_id: str, recipient_name: str = "Lender") -> None:
    """Show the approval card, or point at the one already waiting (no stacking)."""
    if any(a.action == "share_create" for a in pending_approvals(session, worker_id)):
        messages.text(
            session,
            "มีการ์ดขอแชร์รออยู่ด้านบนแล้ว แตะ “ยืนยัน แชร์เลย” หรือ “ยังก่อน” บนการ์ดนั้นได้เลย",
            "A share request is already waiting above. Tap “Yes, share” or “Not now” on that card.",
            None,
            worker_id,
        )
        return
    request_share(session, worker_id, recipient_name)


def _set_approval_status(session: Session, action_id: str, status: str) -> None:
    for message in session.query(db.ChatMessage).filter_by(kind="approval").all():
        if message.payload.get("action_id") == action_id:
            message.payload = {**message.payload, "status": status}
    session.flush()


def pending_approvals(session: Session, worker_id: str = DEMO_WORKER_ID) -> list[db.PendingAction]:
    now = clock.now_iso(session)
    return [
        action
        for action in session.query(db.PendingAction).filter_by(worker_id=worker_id, status="pending").all()
        if action.expires_at > now
    ]


def decide(session: Session, action_id: str, decision: str, worker_id: str = DEMO_WORKER_ID) -> str:
    """Run or decline an approval. This is the only path that can share data."""
    if decision not in ("yes", "no", "later"):
        raise ChatError(422, "decision must be 'yes', 'no' or 'later'.")
    action = session.get(db.PendingAction, action_id)
    if action is None or action.worker_id != worker_id:
        raise ChatError(404, "This approval does not exist.")
    if action.status != "pending":
        raise ChatError(409, f"This approval was already {action.status}.")
    if action.expires_at <= clock.now_iso(session):
        action.status = "expired"
        _set_approval_status(session, action.id, "expired")
        raise ChatError(410, "This approval has expired. Nothing was shared. Please ask again.")

    if decision != "yes":
        action.status = "declined"
        _set_approval_status(session, action.id, "declined")
        messages.text(session, "ได้เลย ยังไม่ได้แชร์อะไรออกไป", "No problem. Nothing was shared.", main_quick_replies(), worker_id)
        return action.status

    action.status = "approved"
    _set_approval_status(session, action.id, "approved")
    if action.action == "share_create":
        grant, token = share.create_grant(
            session,
            action.params.get("recipient_name", "Lender"),
            int(action.params.get("expires_in_days", DEFAULT_SHARE_DAYS)),
            worker_id,
        )
        url = f"{config.BASE_URL}/share/{token}"
        expires = clock.parse_iso(grant.expires_at).astimezone(clock.BANGKOK).date().isoformat()
        messages.card(
            session,
            title=B("ลิงก์แชร์พร้อมแล้ว", "Your share link is ready"),
            subtitle=B("ผู้รับไม่ต้องมีบัญชี LINE", "The recipient needs no LINE account"),
            rows=[
                {"label": B("แชร์ให้", "Shared with"), "value": grant.recipient_name},
                {"label": B("หมดอายุ", "Expires"), "value": expires},
            ],
            note=B(
                "ทุกคนที่มีลิงก์นี้ดูพาสปอร์ตของคุณได้จนกว่าจะหมดอายุ ยกเลิกได้ทุกเมื่อ และฉันจะแจ้งเมื่อมีคนเปิดดู",
                "Anyone with this link can view your Passport until it expires. You can revoke it at any time, and I will tell you when it is opened.",
            ),
            buttons=[
                {"label": B("เปิดหน้าที่ผู้ให้กู้เห็น", "Open the lender view"), "url": url},
                {"label": B("จัดการลิงก์", "Manage links"), "url": "/consent"},
            ],
            extra={"copy_text": url},
            worker_id=worker_id,
        )
        messages.log(
            session,
            "share_created",
            f"สร้างลิงก์แชร์ให้ {grant.recipient_name} หลังจากคุณกดยืนยัน",
            f"Created a share link for {grant.recipient_name} after you tapped Yes",
            worker_id,
            grant_id=grant.id,
        )
    elif action.action == "share_extend":
        try:
            grant = share.extend(session, action.params["grant_id"], int(action.params.get("days", DEFAULT_SHARE_DAYS)))
        except (share.ShareNotFound, share.ShareGone) as exc:
            raise ChatError(410, str(exc)) from exc
        messages.text(
            session,
            f"ขยายเวลาลิงก์ของ {grant.recipient_name} แล้ว",
            f"Extended the link for {grant.recipient_name}.",
            main_quick_replies(),
            worker_id,
        )
        messages.log(session, "share_extended", f"ขยายเวลาลิงก์ของ {grant.recipient_name}", f"Extended the link for {grant.recipient_name}", worker_id)
    else:  # pragma: no cover - guarded by the code that creates actions
        raise ChatError(500, f"Unknown action '{action.action}'.")
    return action.status


# --- Parsing ----------------------------------------------------------------

_LLM_INTENTS = {
    "income", "expense", "summary", "passport", "share", "statement", "readiness",
    "pause", "resume", "stop", "less", "more", "help", "greeting", "unknown",
}
_LLM_SYSTEM = (
    "You read one short chat message from a Thai small-business owner and return JSON only: "
    '{"intent": one of ' + ", ".join(sorted(_LLM_INTENTS)) + ', "amount_thb": integer or null, '
    '"date": "YYYY-MM-DD" or null, "label": "Cash sales" | "Transfer sales" | "Delivery income" | null}. '
    "Use only what the message says. Never guess an amount. Today is {today}."
)


def _llm_parse(text: str, today: date) -> Optional[parser.ParsedMessage]:
    from lib import llm  # optional module; only used when a key is set

    # A short timeout: this runs inside the request, and the rule-based result is the fallback.
    data = llm.complete_json(text, system=_LLM_SYSTEM.replace("{today}", today.isoformat()), timeout=8)
    intent = data.get("intent")
    if intent not in _LLM_INTENTS or intent == "unknown":
        return None
    amount = data.get("amount_thb")
    if intent in ("income", "expense"):
        if not isinstance(amount, int) or isinstance(amount, bool) or not (0 < amount <= parser.MAX_AMOUNT):
            return None
        # A model may only report an amount that is literally present in the message.
        if amount not in [found for _, found in parser.find_amounts(text)]:
            return None
    day = data.get("date")
    try:
        day = date.fromisoformat(day).isoformat() if day else today.isoformat()
    except (TypeError, ValueError):
        day = today.isoformat()
    label = data.get("label") if data.get("label") in ("Cash sales", "Transfer sales", "Delivery income") else None
    return parser.ParsedMessage(
        intent=intent,
        amount_thb=amount if intent in ("income", "expense") else None,
        date=day if intent in ("income", "expense") else None,
        label=(label or capture.CASH_LABEL) if intent == "income" else None,
        confidence=0.8,
        raw_text=text,
    )


_ANSWER_SYSTEM = (
    "You answer one question from the owner of a small Thai business about their own money, "
    "using ONLY the JSON ledger context provided. Reply with JSON only: "
    '{"th": "<answer in Thai>", "en": "<answer in English>"}. Two or three plain sentences in each language. '
    "Use only numbers that appear in the context; never estimate, add up or invent a figure that is not there. "
    "If the context cannot answer the question, say so plainly. "
    "Never give financial advice, never recommend borrowing or any product, and never judge the owner."
)


def answer_question(text: str, context: dict) -> Optional[dict]:
    """Let a model answer a free-form question from the ledger. Returns `{th, en}`
    or None. Touches no database: run it before opening a session.

    The model only words the answer. Plain code checks that every number in it
    appears in the ledger context, and drops the answer if not.
    """
    if not config.llm_enabled():
        return None
    try:
        from lib import llm
        from lib.summary import unsupported_numbers

        reply = llm.complete_json(
            "Question: " + text + "\n\nLedger context:\n" + json.dumps(context, ensure_ascii=False),
            system=_ANSWER_SYSTEM,
            timeout=12,
        )
        th, en = reply.get("th"), reply.get("en")
        if not isinstance(th, str) or not isinstance(en, str) or not th.strip() or not en.strip():
            return None
        if len(th) > 600 or len(en) > 600:
            return None
        allowed = {"context": context, "question": text}
        if unsupported_numbers(th, allowed) or unsupported_numbers(en, allowed):
            logger.warning("A model answer used numbers that are not in the ledger; it was not shown")
            return None
        return {"th": th.strip(), "en": en.strip()}
    except Exception as exc:  # noqa: BLE001 - the built-in help is the fallback
        logger.warning("Answering from the ledger failed: %s", exc)
        return None


def parse_text(text: str, today: date) -> parser.ParsedMessage:
    """Rules first; a model only if the rules cannot read the message and a key is set.

    Touches no database, so callers run it BEFORE opening a session: a model call
    must never happen while a database transaction is open.
    """
    parsed = parser.parse_message(text, today)
    if parsed.intent == "unknown" and config.llm_enabled():
        try:
            parsed = _llm_parse(text, today) or parsed
        except Exception as exc:  # noqa: BLE001 - the rule-based result stands
            logger.warning("LLM parsing failed, using the rule-based parser: %s", exc)
    return parsed


# --- Entry points -----------------------------------------------------------


def handle_text(
    session: Session,
    text: str,
    worker_id: str = DEMO_WORKER_ID,
    parsed: Optional[parser.ParsedMessage] = None,
    answer: Optional[dict] = None,
) -> None:
    """Handle one typed message. Pass `parsed` (from `parse_text`, run outside the
    session) to allow model help; without it only the rule-based parser is used.
    `answer` is an optional `{th, en}` reply from `answer_question`, used only
    when the message is not something the app acts on."""
    text = (text or "").strip()[:MAX_TEXT]
    if not text:
        raise ChatError(422, "The message is empty.")
    messages.user_text(session, text, worker_id)
    if not is_consented(session, worker_id):
        if parser.parse_message(text, clock.today_bkk(session)).intent == "consent":
            _agree(session, worker_id)
        else:
            send_consent_request(session, worker_id)
        return

    if parsed is None or parsed.raw_text != text:
        parsed = parser.parse_message(text, clock.today_bkk(session))
    intent = parsed.intent
    # Right after "Take payment", a bare number is the amount to charge, not a sale to record.
    awaiting = _awaiting_charge_amount(session, worker_id)
    bare_number = intent == "income" and parsed.confidence < CONFIRM_BELOW and not parsed.source_hint
    if intent == "charge" or (awaiting and bare_number):
        if parsed.amount_thb:
            _take_payment(session, worker_id, parsed.amount_thb)
        else:
            _ask_charge_amount(session, worker_id)
    elif intent == "income":
        _income(session, worker_id, parsed)
    elif intent == "expense":
        _expense(session, worker_id, parsed)
    elif intent == "summary":
        summary_card(session, worker_id)
    elif intent == "unknown" and answer:
        # A model answered a free-form question from the ledger; its numbers were checked.
        messages.text(session, answer["th"], answer["en"], main_quick_replies(), worker_id)
    elif intent == "passport":
        passport_card(session, worker_id)
    elif intent == "share":
        _start_share(session, worker_id, _recipient_from(text))
    elif intent == "statement":
        statements_card(session, worker_id)
    elif intent == "readiness":
        readiness_card(session, worker_id)
    elif intent in ("pause", "resume", "stop", "less", "more"):
        _preference(session, worker_id, intent)
    elif intent.startswith("checkin_"):
        _checkin(session, worker_id, intent.removeprefix("checkin_"))
    elif intent == "consent" and pending_approvals(session, worker_id):
        messages.text(
            session,
            "เพื่อความปลอดภัย กรุณาแตะปุ่มบนการ์ดเพื่อยืนยัน การพิมพ์ไม่สามารถใช้แชร์ข้อมูลได้",
            "To keep you safe, please tap the button on the card to confirm. Typing cannot share your data.",
            None,
            worker_id,
        )
    else:
        help_message(session, worker_id, unknown=(intent == "unknown"))


_ACTION_ECHO = {
    "consent_agree": B("ยินยอม", "Agree"),
    "contact_yes": B("ได้เลย", "Yes, please"),
    "contact_no": B("ยังก่อน", "Not now"),
    "checkin_same": B("เหมือนเดิม", "Same as usual"),
    "checkin_good": B("ขายดี", "Good"),
    "checkin_okay": B("พอได้", "Okay"),
    "checkin_slow": B("เงียบ", "Slow"),
    "charge_start": B("รับเงิน", "Take payment"),
    "summary": B("สรุปยอด", "Summary"),
    "open_passport": B("ดูพาสปอร์ต", "Passport"),
    "share_start": B("แชร์ให้ผู้ให้กู้", "Share with a lender"),
    "statement": B("ใบสรุปรายได้", "Statements"),
    "readiness": B("ความพร้อม", "Readiness"),
    "income_cancel": B("ไม่ใช่", "No"),
    "pause": B("พัก", "Pause"),
    "resume": B("กลับมาทัก", "Resume"),
    "stop": B("หยุด", "Stop"),
    "nudge_less": B("ทักน้อยลง", "Less often"),
    "nudge_more": B("ทักมากขึ้น", "More often"),
}


def handle_action(session: Session, action: str, worker_id: str = DEMO_WORKER_ID) -> None:
    """A quick reply or card button was tapped."""
    action = (action or "").strip()
    if not action:
        raise ChatError(422, "action is required.")
    echo = _ACTION_ECHO.get(action)
    if echo:
        messages.post(session, "user", "text", {"text": echo}, worker_id)

    if action == "consent_agree":
        _agree(session, worker_id)
        return
    if not is_consented(session, worker_id):
        send_consent_request(session, worker_id)
        return

    if action in ("contact_yes", "contact_no"):
        _contact_answer(session, worker_id, action == "contact_yes")
    elif action.startswith("checkin_") and action.removeprefix("checkin_") in capture.CHECKIN_LEVELS:
        _checkin(session, worker_id, action.removeprefix("checkin_"))
    elif action == "charge_start":
        _ask_charge_amount(session, worker_id)
    elif action.startswith("charge:"):
        try:
            amount_int = int(action.split(":", 1)[1])
        except ValueError as exc:
            raise ChatError(422, "Malformed charge action.") from exc
        _awaiting_charge_amount(session, worker_id)  # the question has been answered
        _take_payment(session, worker_id, amount_int)
    elif action == "summary":
        summary_card(session, worker_id)
    elif action == "open_passport":
        passport_card(session, worker_id)
    elif action == "share_start":
        _start_share(session, worker_id)
    elif action == "statement":
        statements_card(session, worker_id)
    elif action == "readiness":
        readiness_card(session, worker_id)
    elif action in ("pause", "resume", "stop"):
        _preference(session, worker_id, action)
    elif action in ("nudge_less", "nudge_more"):
        _preference(session, worker_id, action.removeprefix("nudge_"))
    elif action == "income_cancel":
        messages.text(session, "ได้เลย ไม่ได้บันทึก", "No problem, nothing was recorded.", main_quick_replies(), worker_id)
    elif action.startswith("income_confirm:"):
        parts = action.split(":")
        try:
            if len(parts) not in (3, 4):
                raise ValueError("wrong number of parts")
            amount_int = int(parts[1])
            day = parts[2]
            date.fromisoformat(day)
            label = _CONFIRM_LABELS[parts[3] if len(parts) == 4 else "cash"]
        except (ValueError, KeyError) as exc:
            raise ChatError(422, "Malformed income_confirm action.") from exc
        if not (0 < amount_int <= parser.MAX_AMOUNT) or day > clock.today_bkk(session).isoformat():
            raise ChatError(422, "Malformed income_confirm action.")
        _record_income(session, worker_id, amount_int, day, label, f"confirmed in chat: {amount_int}")
    elif action.startswith("undo_expense:"):
        _undo_expense(session, worker_id, action.split(":", 1)[1])
    elif action.startswith("undo:"):
        _undo(session, worker_id, action.split(":", 1)[1])
    elif action.startswith("nudge:"):
        from lib import nudges  # imported here to avoid a circular import

        nudges.handle_chat_action(session, action, worker_id)
    else:
        raise ChatError(422, f"Unknown action '{action}'.")


def handle_file(
    session: Session, *, filename: str, data: bytes, mime: str, worker_id: str = DEMO_WORKER_ID
) -> db.Evidence:
    """A file arrived in chat. Consent is required before any file is accepted."""
    if not is_consented(session, worker_id):
        send_consent_request(session, worker_id)
        raise ChatError(403, "Please agree to the consent message before sending files.")
    evidence = pipeline.create_evidence(session, filename=filename, data=data, mime=mime, worker_id=worker_id)
    messages.post(
        session,
        "user",
        "file",
        {"filename": evidence.filename, "mime": mime, "size": len(data), "evidence_id": evidence.id},
        worker_id,
    )
    messages.status(
        session,
        f"ได้รับ {evidence.filename} แล้ว กำลังอ่าน",
        f"Received {evidence.filename}. Reading it now.",
        "working",
        worker_id,
    )
    return evidence


def transcribe(data: bytes, mime: str) -> Optional[str]:
    """Voice note to text. Returns None when it could not be heard. Touches no
    database: run it before opening a session."""
    try:
        from lib import llm

        return llm.transcribe(data, mime).strip()
    except Exception as exc:  # noqa: BLE001 - the caller tells the owner plainly
        logger.warning("Transcription failed: %s", exc)
        return None


_NOT_TRANSCRIBED = object()


def handle_audio(
    session: Session,
    *,
    data: bytes = b"",
    mime: str = "",
    worker_id: str = DEMO_WORKER_ID,
    transcript=_NOT_TRANSCRIBED,
) -> None:
    """A voice note: transcribed only when an AI key is set. Callers that can
    should pass `transcript` from `transcribe()`, run outside the session."""
    if not config.llm_enabled():
        messages.text(
            session,
            "ข้อความเสียงต้องใช้คีย์ AI (ตัวเลือกเสริม) ตอนนี้พิมพ์หรือแตะปุ่มแทนได้เลย",
            "Voice notes need the optional AI key. For now, please type or tap instead.",
            main_quick_replies(),
            worker_id,
        )
        return
    if transcript is _NOT_TRANSCRIBED:
        transcript = transcribe(data, mime)
    if transcript is None:
        messages.text(session, "ฟังข้อความเสียงนี้ไม่ได้ ลองพิมพ์แทนได้ไหม", "I could not hear that voice note. Could you type it instead?", None, worker_id)
        return
    if not transcript:
        messages.text(session, "ไม่ได้ยินข้อความในเสียงนี้ ลองอีกครั้งได้ไหม", "I could not make out any words. Could you try again?", None, worker_id)
        return
    handle_text(session, transcript, worker_id)


# --- Pipeline listener: status and results appear in chat by themselves -----


def _platform_result(session: Session, evidence: db.Evidence, line: db.IncomeLine) -> None:
    source = evidence.source_name or "Platform"
    period = f"{evidence.period_start} to {evidence.period_end}"
    period_th = f"{evidence.period_start} ถึง {evidence.period_end}"
    if line.tier == "flagged":
        reasons = [messages.FLAG_REASONS[f] for f in line.flags if f in messages.FLAG_REASONS]
        messages.status(
            session,
            f"{source} ({period_th}): {money(line.amount_thb)} พบสิ่งที่อาจเป็นปัญหา จึงยังไม่นับรวม "
            f"เพราะ{' และ'.join(r['th'] for r in reasons)} นี่ไม่ใช่การกล่าวหา ส่งไฟล์ต้นฉบับมาได้ ฉันจะตรวจใหม่ให้",
            f"{source} ({period}): {money(line.amount_thb)}. Possible issue detected. Not counted, because "
            f"{' and '.join(r['en'] for r in reasons)}. This is not an accusation: send the original and I will check again.",
            "warn",
            evidence.worker_id,
        )
    elif line.tier == "bank_verified":
        credit = session.get(db.Credit, line.matched_credit_id) if line.matched_credit_id else None
        detail_th = f"ตรงกับเงินเข้าบัญชี {money(credit.amount_thb)} วันที่ {credit.date}" if credit else "ตรงกับเงินเข้าบัญชี"
        detail_en = f"Matched to a {money(credit.amount_thb)} deposit on {credit.date}" if credit else "Matched to a bank deposit"
        messages.status(
            session,
            f"{source} ({period_th}): {money(line.amount_thb)} {detail_th} ยืนยันแล้ว",
            f"{source} ({period}): {money(line.amount_thb)}. {detail_en}. Bank-verified.",
            "done",
            evidence.worker_id,
        )
    else:
        messages.status(
            session,
            f"{source} ({period_th}): {money(line.amount_thb)} ยังไม่พบเงินเข้าบัญชีที่ตรงกัน จึงนับเป็นรายได้ที่แพลตฟอร์มรายงาน",
            f"{source} ({period}): {money(line.amount_thb)}. No matching deposit found yet, so it counts as platform-reported.",
            "done",
            evidence.worker_id,
        )


def on_evidence(session: Session, evidence: db.Evidence) -> None:
    """Called by the pipeline when a file is done or failed."""
    worker_id = evidence.worker_id
    if evidence.status == "failed":
        messages.status(
            session,
            f"อ่านไฟล์ {evidence.filename} ไม่ได้: {evidence.error or 'ไม่ทราบสาเหตุ'}",
            f"I could not read {evidence.filename}: {evidence.error or 'unknown reason'}",
            "warn",
            worker_id,
        )
        return
    if evidence.used_fallback:
        messages.status(
            session,
            f"อ่าน {evidence.filename} จากข้อมูลตัวอย่าง (จำลอง) เพราะไม่ได้ตั้งค่าคีย์ AI",
            f"Read {evidence.filename} from sample data (simulated), because no AI key is set.",
            "working",
            worker_id,
        )
    if evidence.source_type == "bank_statement":
        credits = session.query(db.Credit).filter_by(evidence_id=evidence.id).all()
        credit_ids = {credit.id for credit in credits}
        matched = (
            session.query(db.IncomeLine)
            .filter(db.IncomeLine.worker_id == worker_id, db.IncomeLine.matched_credit_id.in_(credit_ids))
            .count()
            if credit_ids
            else 0
        )
        messages.status(
            session,
            f"อ่านรายการเดินบัญชี {evidence.filename}: พบเงินเข้า {len(credits)} รายการ "
            f"จับคู่กับรายได้ได้ {matched} รายการ (เงินเข้าบัญชีใช้ยืนยันเท่านั้น ไม่นับเป็นรายได้ซ้ำ)",
            f"Read bank statement {evidence.filename}: {len(credits)} deposits found, {matched} matched to your income. "
            "(Deposits only verify. They are never counted as income again.)",
            "done",
            worker_id,
        )
    else:
        for line in session.query(db.IncomeLine).filter_by(evidence_id=evidence.id).all():
            _platform_result(session, evidence, line)
    messages.log(
        session,
        "evidence_read",
        f"อ่านและตรวจไฟล์ {evidence.filename} โดยอัตโนมัติ",
        f"Read and checked {evidence.filename} automatically",
        worker_id,
        evidence_id=evidence.id,
    )
    still_processing = session.query(db.Evidence).filter_by(worker_id=worker_id, status="processing").count()
    if still_processing == 0:
        passport_card(session, worker_id, updated=True)


if on_evidence not in pipeline.listeners:
    pipeline.listeners.append(on_evidence)
