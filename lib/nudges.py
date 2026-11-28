"""Proactive nudges: the app speaks first, but never acts alone.

Plain code decides WHEN a nudge exists (`evaluate_nudges`, a pure function).
AI, if a key is set, only smooths the wording (`lib.nudge_text`).

Guardrails, enforced in `allowed`:
- nothing before the owner allows proactive messages;
- nothing while paused, and Pause and Stop always work;
- nothing between 21:00 and 08:00 Thailand time;
- at most one nudge a day. The evening check-in and the Sunday summary are the
  two routines the owner opted into when allowing messages, and a "your lender
  opened your Passport" alert is sent when it happens;
- every action needs an explicit tap. Extending or sharing happens only in `act`.
- no financial advice, never moves money, wording stays about the owner's own data.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from lib import capture, clock, db, messages, metrics, share
from lib import passport as passport_lib
from lib import readiness as readiness_lib
from lib.messages import B, money
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.nudges")

ROUTINES = ("daily_checkin", "weekly_brief")
ALERTS = ("link_viewed",)
# Highest priority first: this decides which nudge takes the day's single slot.
PRIORITY = (
    "flagged_line",
    "missing_evidence",
    "link_expiring",
    "missing_day",
    "income_change",
    "loan_readiness",
)
LESS_LEVEL_TYPES = ("flagged_line", "missing_evidence", "link_expiring")
# Nudges about a condition that can be fixed: once it is fixed they close by themselves.
RESOLVABLE = ("flagged_line", "missing_evidence", "link_expiring")
EXTEND_DAYS = 30


@dataclass
class NudgeSpec:
    type: str
    item_ref: str
    data: dict = field(default_factory=dict)
    buttons: list[dict] = field(default_factory=list)


def _button(th: str, en: str, action: str) -> dict:
    # `label` is English (the contract's plain string); `label_b` adds Thai.
    return {"label": en, "label_b": B(th, en), "action": action}


BUTTONS = {
    "missing_evidence": [_button("ส่งรายการเดินบัญชี", "Send statement", "send_statement"), _button("ไว้ทีหลัง", "Later", "later")],
    "flagged_line": [_button("ส่งไฟล์ต้นฉบับ", "Send original", "send_original"), _button("ปิดการแจ้งนี้", "Dismiss", "dismiss")],
    "link_viewed": [_button("ดูประวัติการเปิด", "View log", "view_log")],
    "link_expiring": [_button("ขยายเวลา", "Extend", "extend"), _button("ปล่อยให้หมดอายุ", "Let it expire", "let_expire")],
    "income_change": [_button("เปิดพาสปอร์ต", "Open Passport", "open_passport")],
    "weekly_brief": [_button("เปิดพาสปอร์ต", "Open Passport", "open_passport")],
    "loan_readiness": [_button("เปิดพาสปอร์ต", "Open Passport", "open_passport")],
    "daily_checkin": [],
    "missing_day": [
        _button("เหมือนเดิม", "Same as usual", "same"),
        _button("วันนั้นหยุด", "Closed that day", "closed"),
        _button("ไว้ทีหลัง", "Later", "later"),
    ],
}


# --- Pure evaluation --------------------------------------------------------


def _covers(statements: list[dict], period_end: str) -> bool:
    """True when an uploaded statement covers the three days after `period_end`."""
    try:
        end = datetime.fromisoformat(period_end).date()
    except (TypeError, ValueError):
        return False
    first, last = (end + timedelta(days=1)).isoformat(), (end + timedelta(days=3)).isoformat()
    return any(s["period_start"] <= first and last <= s["period_end"] for s in statements if s.get("period_start") and s.get("period_end"))


def week_figures(lines: list[dict], today_iso: str) -> dict:
    """Totals for the seven days ending today, by label."""
    today = datetime.fromisoformat(today_iso).date()
    start = (today - timedelta(days=6)).isoformat()
    by_label: dict[str, int] = {}
    verified = 0
    statements = 0
    for line in lines:
        if line["counted"] and start <= line["earned_on"] <= today_iso:
            if line.get("covers_a_period"):
                statements += line["amount_thb"]  # a monthly statement is not this week's income
                continue
            by_label[line["label"]] = by_label.get(line["label"], 0) + line["amount_thb"]
            if line["tier"] in ("bank_verified", "payment_verified"):
                verified += line["amount_thb"]
    total = sum(by_label.values())
    return {
        "week_total_thb": total,
        "statements_thb": statements,
        "by_source": [{"label": k, "amount_thb": v} for k, v in sorted(by_label.items(), key=lambda kv: -kv[1])],
        "verified_share_pct": round(verified * 100 / total) if total else 0,
    }


def evaluate_nudges(state: dict, now: datetime) -> list[NudgeSpec]:
    """Return every nudge that should exist for this state at this moment.

    Pure: no database, no clock, no model. `state` is built by `build_state`.
    """
    local = now.astimezone(clock.BANGKOK)
    today = local.date()
    today_iso = today.isoformat()
    lines = state.get("lines", [])
    specs: list[NudgeSpec] = []

    for line in lines:
        if line["tier"] == "platform_reported":
            specs.append(
                NudgeSpec(
                    "missing_evidence",
                    line["id"],
                    {
                        "label": line["label"],
                        "amount_thb": line["amount_thb"],
                        "period_end": line.get("period_end") or line["earned_on"],
                        "statement_covered": _covers(state.get("statements", []), line.get("period_end") or line["earned_on"]),
                    },
                )
            )
        elif line["tier"] == "flagged":
            specs.append(
                NudgeSpec("flagged_line", line["id"], {"label": line["label"], "amount_thb": line["amount_thb"], "flags": list(line.get("flags", []))})
            )

    for view in state.get("views", []):
        viewed = clock.parse_iso(view["viewed_at"]).astimezone(clock.BANGKOK)
        specs.append(NudgeSpec("link_viewed", view["id"], {"recipient_name": view["recipient_name"], "viewed_at_bkk": f"{viewed:%H:%M}", "grant_id": view["grant_id"]}))

    for grant in state.get("grants", []):
        if grant.get("revoked_at"):
            continue
        expires = clock.parse_iso(grant["expires_at"])
        if now < expires <= now + timedelta(days=3):
            days_left = max(1, math.ceil((expires - now).total_seconds() / 86400))
            # The expiry date is part of the reference, so a link that was extended
            # gets a fresh reminder when its new expiry comes round.
            item_ref = f"{grant['id']}:{grant['expires_at'][:10]}"
            specs.append(NudgeSpec("link_expiring", item_ref, {"recipient_name": grant["recipient_name"], "days_left": days_left, "grant_id": grant["id"]}))

    complete = [m for m in state.get("months", []) if not m.get("in_progress")]
    if len(complete) >= 2:
        latest, earlier = complete[-1], complete[:-1]
        average = sum(m["counted_thb"] for m in earlier) / len(earlier)
        if average > 0 and latest["counted_thb"] < 0.75 * average:
            specs.append(
                NudgeSpec(
                    "income_change",
                    latest["month"],
                    {
                        "latest_month": latest["month"],
                        "latest_thb": latest["counted_thb"],
                        "average_thb": int(round(average)),
                        "percent_below": int(round((1 - latest["counted_thb"] / average) * 100)),
                    },
                )
            )

    if local.weekday() == 6 and local.hour >= 9 and lines:
        data = week_figures(lines, today_iso)
        data["needs_you"] = sum(1 for line in lines if line["tier"] in ("flagged", "platform_reported"))
        specs.append(NudgeSpec("weekly_brief", f"week:{today_iso}", data))

    cash_days = {line["earned_on"] for line in lines if line.get("is_cash")}
    usual = int(state.get("usual_thb", capture.DEFAULT_USUAL_THB))
    if 19 <= local.hour < 21 and today_iso not in cash_days:
        specs.append(NudgeSpec("daily_checkin", f"day:{today_iso}", {"usual_thb": usual}))

    yesterday = (today - timedelta(days=1)).isoformat()
    fortnight_ago = (today - timedelta(days=14)).isoformat()
    records_cash = any(fortnight_ago <= day < yesterday for day in cash_days)
    if local.hour >= 9 and records_cash and yesterday not in cash_days:
        specs.append(NudgeSpec("missing_day", f"missing:{yesterday}", {"date": yesterday, "usual_thb": usual}))

    percent = int(state.get("readiness_percent", 0))
    if percent >= 50 and complete:
        bucket = percent // 10 * 10
        specs.append(NudgeSpec("loan_readiness", f"ready:{bucket}", {"percent": percent, "top_tip": state.get("readiness_tip") or B("", "")}))

    for spec in specs:
        spec.buttons = BUTTONS.get(spec.type, [])
    return specs


def allowed(worker: dict, now: datetime, nudge_type: str, sent_today: int, force: bool = False) -> tuple[bool, str]:
    """Guardrails for one proactive message. Pure. `force` is for demo buttons:
    it skips quiet hours and the daily cap, never consent or a pause."""
    if not worker.get("contact_consent"):
        return False, "no_consent"
    paused_until = worker.get("paused_until")
    if paused_until and now < clock.parse_iso(paused_until):
        return False, "paused"
    if force:
        return True, "ok"
    if clock.in_quiet_hours(now):
        return False, "quiet_hours"
    level = worker.get("nudge_level", "normal")
    if nudge_type in ROUTINES or nudge_type in ALERTS:
        return True, "ok"
    if level == "less" and nudge_type not in LESS_LEVEL_TYPES:
        return False, "owner_asked_for_less"
    if sent_today >= 1:
        return False, "daily_cap"
    return True, "ok"


# --- State ------------------------------------------------------------------


def _worker_state(worker: db.Worker) -> dict:
    return {
        "contact_consent": bool(worker.contact_consent_at),
        "paused_until": worker.paused_until,
        "nudge_level": worker.nudge_level or "normal",
    }


def build_state(session: Session, worker_id: str = DEMO_WORKER_ID) -> dict:
    worker = session.get(db.Worker, worker_id)
    rows = session.query(db.IncomeLine).filter_by(worker_id=worker_id).all()
    lines = [
        {
            "id": row.id,
            "label": row.label,
            "amount_thb": row.amount_thb,
            "earned_on": row.earned_on,
            "tier": row.tier,
            "counted": bool(row.counted),
            "period_end": row.period_end,
            "flags": list(row.flags or []),
            "is_cash": capture.is_daily_cash(row),
            "covers_a_period": capture.is_statement_for_a_period(row),
        }
        for row in rows
    ]
    statements = [
        {"period_start": e.period_start, "period_end": e.period_end}
        for e in session.query(db.Evidence).filter_by(worker_id=worker_id, source_type="bank_statement", status="done")
    ]
    grants = session.query(db.ShareGrant).filter_by(worker_id=worker_id).all()
    grant_names = {g.id: g.recipient_name for g in grants}
    views = [
        {"id": v.id, "grant_id": v.share_grant_id, "recipient_name": grant_names[v.share_grant_id], "viewed_at": v.viewed_at}
        for v in session.query(db.ShareView).filter(db.ShareView.share_grant_id.in_(list(grant_names) or [""]))
    ]
    today = clock.today_bkk(session)
    computed = metrics.compute_metrics(rows, today.strftime("%Y-%m"))
    readiness = readiness_lib.compute_readiness(passport_lib.build_passport(session, worker_id)) if rows else {"percent": 0, "top_tip": B("", "")}
    return {
        "worker": _worker_state(worker),
        "lines": lines,
        "statements": statements,
        "grants": [{"id": g.id, "recipient_name": g.recipient_name, "expires_at": g.expires_at, "revoked_at": g.revoked_at} for g in grants],
        "views": views,
        "months": computed.get("months", []),
        "usual_thb": capture.usual_daily(session, worker_id, today=today),
        "readiness_percent": readiness["percent"],
        "readiness_tip": readiness["top_tip"],
    }


# --- Wording ----------------------------------------------------------------


def _fallback_text(nudge_type: str, data: dict) -> dict:
    """Used only if the wording module is unavailable. Adds no numbers of its own."""
    return {
        "missing_evidence": B("มีรายได้ที่ยังไม่ได้ยืนยันกับเงินเข้าบัญชี ส่งรายการเดินบัญชีมาได้ไหม", "One payout is not yet matched to a bank deposit. Could you send the statement?"),
        "flagged_line": B("มีรายการที่อาจมีปัญหาและยังไม่ถูกนับรวม ส่งไฟล์ต้นฉบับมาได้ไหม", "One line has a possible issue and is not counted. Could you send the original?"),
        "link_viewed": B("ผู้ให้กู้เปิดดูพาสปอร์ตของคุณแล้ว", "Your lender opened your Passport."),
        "link_expiring": B("ลิงก์แชร์ของคุณใกล้หมดอายุ ต้องการขยายเวลาไหม", "Your share link expires soon. Would you like to extend it?"),
        "income_change": B("รายได้เดือนล่าสุดต่ำกว่าปกติ ลองเปิดดูรายละเอียดได้", "Income in the latest month is lower than usual. You can open the details."),
        "weekly_brief": B("สรุปรายได้ประจำสัปดาห์ของคุณพร้อมแล้ว", "Your weekly income summary is ready."),
        "daily_checkin": B("ยอดขายวันนี้เป็นอย่างไรบ้าง", "How were sales today?"),
        "missing_day": B("เมื่อวานยังไม่มียอดขายที่บันทึกไว้ เหมือนปกติไหม", "No sales were recorded yesterday. Same as usual?"),
        "loan_readiness": B("บันทึกรายได้ของคุณครบถ้วนขึ้นแล้ว", "Your income record is more complete now."),
    }.get(nudge_type, B("มีเรื่องที่ต้องการคุณ", "Something needs you."))


def _text_for(nudge_type: str, data: dict) -> dict:
    try:
        from lib import nudge_text

        result = nudge_text.generate_nudge_text(nudge_type, data)
        if isinstance(result, dict) and result.get("th") and result.get("en"):
            return {"th": result["th"], "en": result["en"]}
    except ModuleNotFoundError:
        pass
    except Exception:  # noqa: BLE001 - never let wording block a nudge
        logger.exception("Nudge wording failed for %s; using the fixed fallback", nudge_type)
    return _fallback_text(nudge_type, data)


# --- Storage and delivery ---------------------------------------------------


def sync(session: Session, worker_id: str = DEMO_WORKER_ID) -> list[db.Nudge]:
    """Store nudges that should exist and do not yet. One per (type, item_ref), ever.

    Also closes nudges whose reason has gone away, so a message about an
    unmatched payout is never sent after the owner has already sent the statement.
    """
    now = clock.now(session)
    state = build_state(session, worker_id)
    specs = evaluate_nudges(state, now)
    wanted = {(spec.type, spec.item_ref) for spec in specs}
    cash_days = {line["earned_on"] for line in state["lines"] if line["is_cash"]}
    oldest_missing_day = (now.astimezone(clock.BANGKOK).date() - timedelta(days=3)).isoformat()
    rows = session.query(db.Nudge).filter_by(worker_id=worker_id).all()
    for nudge in rows:
        if nudge.status == "pending" and nudge.type in ALERTS:
            if now - clock.parse_iso(nudge.created_at) > timedelta(days=1):
                nudge.status = "dismissed"  # an alert held back for a day is old news
        elif nudge.type == "missing_day":
            # Worth asking for a few days, unless the day has been filled in since.
            day = nudge.item_ref.split(":", 1)[-1]
            if nudge.status in ("pending", "sent") and (day in cash_days or day < oldest_missing_day):
                nudge.status = "dismissed"
        elif (nudge.type, nudge.item_ref) not in wanted and (
            (nudge.status == "pending" and not _snoozed(nudge, now))
            or (nudge.status == "sent" and nudge.type in RESOLVABLE)
        ):
            nudge.status = "dismissed"
    existing = {(n.type, n.item_ref): n for n in rows}
    created = []
    for spec in specs:
        current = existing.get((spec.type, spec.item_ref))
        if current is not None:
            # Not sent yet: keep its facts and wording current ("2 days left", not "3").
            if current.status == "pending" and current.sent_at is None:
                kept = {k: v for k, v in (current.data or {}).items() if k == "snooze_until"}
                fresh = {**spec.data, **kept}
                if fresh != current.data:
                    text = _text_for(spec.type, spec.data)
                    current.data, current.text_th, current.text_en = fresh, text["th"], text["en"]
            continue
        text = _text_for(spec.type, spec.data)
        nudge = db.Nudge(
            id=db.new_id("ng"),
            worker_id=worker_id,
            type=spec.type,
            item_ref=spec.item_ref,
            text_th=text["th"],
            text_en=text["en"],
            buttons=spec.buttons,
            data=spec.data,
            status="pending",
            created_at=clock.iso(now),
        )
        session.add(nudge)
        existing[(spec.type, spec.item_ref)] = nudge
        created.append(nudge)
    session.flush()
    return created


def _sent_today(session: Session, worker_id: str, now: datetime) -> int:
    today = now.astimezone(clock.BANGKOK).date()
    count = 0
    for nudge in session.query(db.Nudge).filter(db.Nudge.worker_id == worker_id, db.Nudge.sent_at.isnot(None)):
        if nudge.type in ROUTINES or nudge.type in ALERTS:
            continue
        if clock.parse_iso(nudge.sent_at).astimezone(clock.BANGKOK).date() == today:
            count += 1
    return count


def _snoozed(nudge: db.Nudge, now: datetime) -> bool:
    until = (nudge.data or {}).get("snooze_until")
    return bool(until) and now < clock.parse_iso(until)


def _stale(nudge: db.Nudge, now: datetime) -> bool:
    """A routine belongs to its day: yesterday's check-in is never sent this morning."""
    if nudge.type not in ROUTINES:
        return False
    return nudge.item_ref.split(":", 1)[-1] != now.astimezone(clock.BANGKOK).date().isoformat()


def weekly_card(session: Session, worker_id: str = DEMO_WORKER_ID) -> db.ChatMessage:
    """The Sunday summary by income source, with what would improve the record."""
    state = build_state(session, worker_id)
    today = clock.today_bkk(session)
    week = week_figures(state["lines"], today.isoformat())
    previous = week_figures(state["lines"], (today - timedelta(days=7)).isoformat())
    rows = [{"label": messages.label_b(item["label"]), "value": money(item["amount_thb"])} for item in week["by_source"][:5]]
    rows.append({"label": B("ยืนยันแล้วในสัปดาห์นี้", "Verified this week"), "value": f"{week['verified_share_pct']}%"})
    notes_th, notes_en = [], []
    if week["statements_thb"]:
        notes_th.append(f"ใบสรุปรายเดือนจากแอป {money(week['statements_thb'])} ลงวันที่ในสัปดาห์นี้ นับในยอดรายเดือน ไม่รวมในยอดสัปดาห์นี้")
        notes_en.append(f"Monthly app statements of {money(week['statements_thb'])} are dated this week. They count in the monthly totals, not in this weekly figure.")
    if previous["week_total_thb"]:
        notes_th.append(f"สัปดาห์ก่อนหน้า {money(previous['week_total_thb'])}")
        notes_en.append(f"The week before: {money(previous['week_total_thb'])}.")
    if state["lines"]:
        tip = state["readiness_tip"]
        notes_th.append(f"บันทึกของคุณครบถ้วน {state['readiness_percent']}% ขั้นต่อไป: {tip['th']}")
        notes_en.append(f"Your record is {state['readiness_percent']}% complete. Next step: {tip['en']}")
    needs = sum(1 for line in state["lines"] if line["tier"] in ("flagged", "platform_reported"))
    if needs:
        notes_th.append(f"มี {needs} รายการที่ต้องการคุณ")
        notes_en.append(f"{needs} item{'s' if needs != 1 else ''} need{'s' if needs == 1 else ''} you.")
    return messages.card(
        session,
        title=B("สรุปประจำสัปดาห์", "Weekly summary"),
        subtitle=B(f"7 วันถึง {today.isoformat()} แยกตามแหล่งรายได้", f"7 days to {today.isoformat()}, by income source"),
        rows=rows,
        total={"label": B("รวมสัปดาห์นี้", "This week"), "value": money(week["week_total_thb"])},
        note=B("\n".join(notes_th), "\n".join(notes_en)) if notes_en else None,
        buttons=[
            {"label": B("เปิดพาสปอร์ต", "Open Passport"), "url": "/passport"},
            {"label": B("ใบสรุปรายได้", "Statements"), "action": "statement"},
        ],
        worker_id=worker_id,
    )


def morning_card(session: Session, worker_id: str = DEMO_WORKER_ID) -> db.ChatMessage:
    """A short brief that leads with what needs the owner."""
    state = build_state(session, worker_id)
    today = clock.today_bkk(session)
    yesterday = (today - timedelta(days=1)).isoformat()
    recorded = sum(l["amount_thb"] for l in state["lines"] if l["counted"] and l["earned_on"] == yesterday)
    open_nudges = [
        n for n in session.query(db.Nudge).filter_by(worker_id=worker_id)
        if n.status in ("pending", "sent") and n.type in PRIORITY
    ]
    open_nudges.sort(key=lambda n: PRIORITY.index(n.type))
    rows = [{"label": B("บันทึกเมื่อวาน", "Recorded yesterday"), "value": money(recorded)}]
    for index, nudge in enumerate(open_nudges[:3], start=1):
        rows.append({"label": B(f"ต้องการคุณ {index}", f"Needs you {index}"), "value": nudge.text_en, "value_b": B(nudge.text_th, nudge.text_en)})
    count = len(open_nudges)
    return messages.card(
        session,
        title=B(f"{money(recorded)} เมื่อวาน · {count} เรื่องต้องการคุณ", f"{money(recorded)} yesterday · {count} need{'s' if count == 1 else ''} you"),
        subtitle=B("สรุปตอนเช้า", "Morning brief"),
        rows=rows,
        buttons=[
            {"label": B("ดูข้อความทั้งหมด", "See all messages"), "url": "/messages"},
            {"label": B("เปิดพาสปอร์ต", "Open Passport"), "url": "/passport"},
        ],
        worker_id=worker_id,
    )


def _deliver(session: Session, nudge: db.Nudge) -> None:
    worker_id = nudge.worker_id
    if nudge.type == "daily_checkin":
        capture.evening_prompt(session, worker_id)
    elif nudge.type == "weekly_brief":
        weekly_card(session, worker_id)
    else:
        replies = [
            {"label": button.get("label_b") or B(button["label"], button["label"]), "action": f"nudge:{nudge.id}:{button['action']}"}
            for button in nudge.buttons or []
        ]
        messages.text(session, nudge.text_th, nudge.text_en, replies, worker_id)
    nudge.status = "sent"
    nudge.sent_at = clock.now_iso(session)
    session.flush()
    messages.log(session, "nudge_sent", f"ทักหาคุณเรื่อง: {nudge.text_th}", f"Messaged you first: {nudge.text_en}", worker_id, nudge_id=nudge.id, nudge_type=nudge.type)


def deliver_due(
    session: Session,
    worker_id: str = DEMO_WORKER_ID,
    force: bool = False,
    only_types: Optional[tuple[str, ...]] = None,
) -> tuple[int, str]:
    """Send whatever the guardrails allow right now. Returns (sent, reason)."""
    now = clock.now(session)
    worker = _worker_state(session.get(db.Worker, worker_id))
    pending = []
    for nudge in session.query(db.Nudge).filter_by(worker_id=worker_id, status="pending"):
        if _stale(nudge, now):
            nudge.status = "dismissed"  # its moment has passed; do not send it late
        elif not _snoozed(nudge, now) and (only_types is None or nudge.type in only_types):
            pending.append(nudge)
    session.flush()
    order = ALERTS + ROUTINES + PRIORITY
    pending.sort(key=lambda n: (order.index(n.type) if n.type in order else 99, n.created_at))
    sent, nudges_sent, reason = 0, 0, "nothing_due"
    for nudge in pending:
        capped = nudge.type not in ROUTINES and nudge.type not in ALERTS
        ok, why = allowed(worker, now, nudge.type, _sent_today(session, worker_id, now), force=False)
        if not ok and force:
            ok, why = allowed(worker, now, nudge.type, 0, force=True)
            if ok and capped and nudges_sent >= 1:
                ok, why = False, "daily_cap"  # even a forced run sends one nudge at a time
        if ok:
            _deliver(session, nudge)
            sent += 1
            nudges_sent += 1 if capped else 0  # alerts and routines do not use the nudge slot
            reason = "ok"
        elif sent == 0:
            reason = why
    return sent, reason


def tick(session: Session, worker_id: str = DEMO_WORKER_ID) -> int:
    """Called by the scheduler: work out what should exist, send what is allowed."""
    sync(session, worker_id)
    sent, _reason = deliver_due(session, worker_id)
    return sent


def _mark_routine_sent(session: Session, worker_id: str, nudge_type: str, prefix: str) -> None:
    """Record that today's routine has gone out, so the scheduler does not send it again."""
    now = clock.now(session)
    item_ref = f"{prefix}:{now.astimezone(clock.BANGKOK).date().isoformat()}"
    nudge = session.query(db.Nudge).filter_by(worker_id=worker_id, type=nudge_type, item_ref=item_ref).first()
    if nudge is None:
        text = _fallback_text(nudge_type, {})
        nudge = db.Nudge(
            id=db.new_id("ng"), worker_id=worker_id, type=nudge_type, item_ref=item_ref,
            text_th=text["th"], text_en=text["en"], buttons=BUTTONS.get(nudge_type, []),
            data={}, created_at=clock.iso(now),
        )
        session.add(nudge)
    nudge.status = "sent"
    nudge.sent_at = clock.iso(now)
    session.flush()


def run_job(session: Session, job: str, worker_id: str = DEMO_WORKER_ID) -> dict:
    """Demo buttons. They skip quiet hours and the daily cap, never consent or a pause."""
    worker = _worker_state(session.get(db.Worker, worker_id))
    ok, reason = allowed(worker, clock.now(session), "weekly_brief", 0, force=True)
    if not ok:
        return {"ok": True, "sent": 0, "reason": reason}
    if job == "evening_checkin":
        capture.evening_prompt(session, worker_id)
        _mark_routine_sent(session, worker_id, "daily_checkin", "day")
        return {"ok": True, "sent": 1, "reason": "ok"}
    if job == "weekly_brief":
        weekly_card(session, worker_id)
        _mark_routine_sent(session, worker_id, "weekly_brief", "week")
        return {"ok": True, "sent": 1, "reason": "ok"}
    if job == "morning_brief":
        sync(session, worker_id)
        morning_card(session, worker_id)
        return {"ok": True, "sent": 1, "reason": "ok"}
    if job == "nudges":
        sync(session, worker_id)
        sent, reason = deliver_due(session, worker_id, force=True, only_types=PRIORITY + ALERTS)
        return {"ok": True, "sent": sent, "reason": reason}
    raise ValueError("job must be one of: morning_brief, evening_checkin, weekly_brief, nudges")


# --- Owner actions ----------------------------------------------------------


class NudgeError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def nudge_to_dict(nudge: db.Nudge) -> dict:
    return {
        "id": nudge.id,
        "type": nudge.type,
        "item_ref": nudge.item_ref,
        "text": B(nudge.text_th, nudge.text_en),
        "buttons": nudge.buttons or [],
        "status": nudge.status,
        "created_at": nudge.created_at,
        "sent_at": nudge.sent_at,
    }


def list_nudges(session: Session, worker_id: str = DEMO_WORKER_ID) -> list[dict]:
    sync(session, worker_id)
    rows = session.query(db.Nudge).filter_by(worker_id=worker_id).order_by(db.Nudge.created_at.desc(), db.Nudge.id).all()
    return [nudge_to_dict(n) for n in rows if n.type != "daily_checkin"]


def _snooze(session: Session, nudge: db.Nudge) -> None:
    # `sent_at` is kept on purpose: the nudge still used up today's single slot.
    nudge.data = {**(nudge.data or {}), "snooze_until": clock.iso(clock.now(session) + timedelta(days=1))}
    nudge.status = "pending"


def act(session: Session, nudge_id: str, action: str, worker_id: str = DEMO_WORKER_ID) -> str:
    """The owner pressed a button. Extending a link happens only here."""
    nudge = session.get(db.Nudge, nudge_id)
    if nudge is None or nudge.worker_id != worker_id:
        raise NudgeError(404, "This message does not exist.")
    if nudge.status in ("acted", "dismissed"):
        raise NudgeError(409, f"This message was already {nudge.status}.")
    if action not in [b["action"] for b in nudge.buttons or []]:
        raise NudgeError(422, f"'{action}' is not one of this message's buttons.")
    data = nudge.data or {}
    outcome = "acted"

    if action in ("dismiss", "let_expire"):
        outcome = "dismissed"
        messages.text(session, "รับทราบ ปิดการแจ้งนี้แล้ว", "Understood. I have closed this.", None, worker_id)
    elif action == "later":
        _snooze(session, nudge)
        session.flush()
        messages.text(session, "ได้เลย ฉันจะถามอีกครั้งพรุ่งนี้", "No problem. I will ask again tomorrow.", None, worker_id)
        return nudge.status
    elif action == "send_statement":
        messages.text(
            session,
            "ส่งรายการเดินบัญชี (PDF หรือ CSV) มาที่แชตนี้ได้เลย ฉันจะจับคู่ให้ทันที",
            "Send the statement (PDF or CSV) here in the chat and I will match it straight away.",
            None,
            worker_id,
        )
    elif action == "send_original":
        messages.text(
            session,
            "ส่งภาพหน้าจอต้นฉบับจากแอปมาที่แชตนี้ได้เลย ฉันจะตรวจใหม่ให้",
            "Send the original screenshot from the app here in the chat and I will check it again.",
            None,
            worker_id,
        )
    elif action == "view_log":
        messages.card(
            session,
            title=B("ประวัติการเปิดดู", "Access log"),
            rows=[{"label": B("ผู้รับ", "Recipient"), "value": str(data.get("recipient_name", ""))}, {"label": B("เวลาที่เปิด", "Opened at"), "value": str(data.get("viewed_at_bkk", ""))}],
            buttons=[{"label": B("จัดการลิงก์", "Manage links"), "url": "/consent"}],
            worker_id=worker_id,
        )
    elif action == "extend":
        try:
            grant = share.extend(session, data.get("grant_id") or nudge.item_ref, EXTEND_DAYS)
        except (share.ShareNotFound, share.ShareGone) as exc:
            # The link was revoked or removed after this message was sent.
            nudge.status = "dismissed"
            session.flush()
            raise NudgeError(410, str(exc)) from exc
        messages.text(
            session,
            f"ขยายเวลาลิงก์ของ {grant.recipient_name} ออกไปอีก {EXTEND_DAYS} วันแล้ว",
            f"Extended the link for {grant.recipient_name} by {EXTEND_DAYS} days.",
            None,
            worker_id,
        )
        messages.log(session, "share_extended", f"ขยายเวลาลิงก์ของ {grant.recipient_name} หลังจากคุณกดยืนยัน", f"Extended the link for {grant.recipient_name} after you tapped Extend", worker_id)
    elif action == "open_passport":
        from lib import chat

        chat.passport_card(session, worker_id)
    elif action == "same":
        from lib import chat

        chat._checkin(session, worker_id, "same", day=datetime.fromisoformat(data["date"]).date())
    elif action == "closed":
        messages.text(session, "รับทราบ บันทึกว่าวันนั้นหยุด ไม่มีรายได้", "Understood. I have noted that day as closed, with no income.", None, worker_id)
        messages.log(session, "day_closed", f"บันทึกว่าวันที่ {data.get('date')} หยุด", f"Noted {data.get('date')} as a closed day", worker_id)

    nudge.status = outcome
    session.flush()
    return nudge.status


def dismiss(session: Session, nudge_id: str, worker_id: str = DEMO_WORKER_ID) -> str:
    nudge = session.get(db.Nudge, nudge_id)
    if nudge is None or nudge.worker_id != worker_id:
        raise NudgeError(404, "This message does not exist.")
    nudge.status = "dismissed"
    session.flush()
    return nudge.status


def handle_chat_action(session: Session, action: str, worker_id: str = DEMO_WORKER_ID) -> None:
    """Quick replies of the form `nudge:<id>:<action>`."""
    parts = action.split(":")
    if len(parts) != 3 or parts[0] != "nudge":
        from lib.chat import ChatError

        raise ChatError(422, f"Unknown action '{action}'.")
    try:
        act(session, parts[1], parts[2], worker_id)
    except NudgeError as exc:
        from lib.chat import ChatError

        raise ChatError(exc.status_code, exc.message) from exc


def set_contact(session: Session, consent: bool, paused_until: Optional[str] = None, worker_id: str = DEMO_WORKER_ID) -> dict:
    """POST /api/contact: allow or stop proactive messages, or pause them."""
    worker = session.get(db.Worker, worker_id)
    if paused_until:
        # Raises ValueError on a bad timestamp. A value with no time zone ("2026-12-01")
        # is read as Thailand time, and it is always stored in the one standard form.
        paused_until = clock.iso(clock.parse_iso(paused_until, naive_as=clock.BANGKOK))
    worker.contact_consent_at = (worker.contact_consent_at or clock.now_iso(session)) if consent else None
    worker.paused_until = paused_until if consent else None
    session.flush()
    messages.log(
        session,
        "contact_preference",
        "อนุญาตให้ทักก่อน" if consent else "หยุดการทักก่อน",
        "Allowed proactive messages" if consent else "Stopped proactive messages",
        worker_id,
        paused_until=paused_until,
    )
    return {"contact_consent_at": worker.contact_consent_at, "paused_until": worker.paused_until}


# --- Share-view listener: tell the owner when a lender opens the Passport ----


def on_share_view(session: Session, grant: db.ShareGrant) -> None:
    sync(session, grant.worker_id)
    deliver_due(session, grant.worker_id, only_types=ALERTS)
    messages.log(
        session,
        "passport_viewed",
        f"{grant.recipient_name} เปิดดูพาสปอร์ตของคุณ",
        f"{grant.recipient_name} opened your Passport",
        grant.worker_id,
        grant_id=grant.id,
    )


if on_share_view not in share.view_listeners:
    share.view_listeners.append(on_share_view)
