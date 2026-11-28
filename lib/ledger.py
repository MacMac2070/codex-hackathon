"""The ledger: every movement of money in and out, current and historical.

Money in comes from the income lines the app already keeps (payments, check-ins,
typed sales, app statements). Money out is the expenses the owner reports. The
ledger is not a second copy of that data: it is computed from those two tables
each time it is read, so it is always current and can never drift from them.

It is offered in forms a person or an AI can use:
- `entries` and `periods`: the full history, by entry or by day, week or month;
- `to_jsonl` and `to_csv`: the whole ledger as one file;
- `ai_context`: one compact document with today's figures, trends, breakdowns,
  recent entries and plain notes on what each figure means, sized for a model;
- `export_files`: the same, written to `instance/ledger/` and refreshed by the
  scheduler, for tools that read files rather than call an API.

Net figures are money in (counted lines only) minus money out. Expenses are
self-declared, so "net" is the owner's own working figure, not verified profit.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
from datetime import date, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from lib import capture, clock, config, db
from lib import passport as passport_lib
from lib.types import DEMO_WORKER_ID, VERIFIED_TIERS

logger = logging.getLogger("ruam.ledger")

MAX_AMOUNT = 10_000_000
OTHER = "Other expenses"

# Expense categories: (keywords in Thai and English, label). First match wins.
_CATEGORIES = [
    (["ค่าเช่า", "เช่าที่", "เช่าแผง", "rent"], "Stall rent"),
    (["น้ำมัน", "เติมน้ำมัน", "ค่ารถ", "fuel", "petrol", "gas", "gasoline"], "Fuel"),
    (["ค่าไฟ", "ค่าน้ำ", "ค่าเน็ต", "ค่าโทรศัพท์", "electric", "water bill", "utilities", "internet", "phone bill"], "Utilities"),
    (["ค่าแรง", "ค่าจ้าง", "ลูกจ้าง", "wage", "wages", "salary", "staff"], "Wages"),
    (["ถุง", "กล่อง", "บรรจุ", "แก้ว", "packaging", "bags", "boxes", "cups"], "Packaging"),
    (["อุปกรณ์", "เตา", "ซ่อม", "equipment", "repair", "tools"], "Equipment"),
    (["ค่าธรรมเนียม", "ค่าคอม", "commission", "fee", "fees"], "Fees"),
    (
        ["ของ", "วัตถุดิบ", "หมู", "ไก่", "ผัก", "ข้าว", "ถ่าน", "ซอส", "ตลาด",
         "ingredients", "ingredient", "supplies", "stock", "meat", "pork", "chicken", "vegetables", "rice", "charcoal", "market"],
        "Ingredients",
    ),
]


class LedgerError(ValueError):
    """A problem with what was asked, with a message safe to show."""


def categorise(text: Optional[str]) -> str:
    """Work out an expense category from what the owner typed."""
    from lib import parser  # English keywords need word boundaries ("rent", not "current")

    lowered = (text or "").lower()
    for keywords, label in _CATEGORIES:
        if any(parser._contains(lowered, keyword) >= 0 for keyword in keywords):
            return label
    return OTHER


# --- Expenses ---------------------------------------------------------------


def add_expense(
    session: Session,
    *,
    amount_thb: int,
    spent_on: Optional[str] = None,
    label: Optional[str] = None,
    raw_text: Optional[str] = None,
    worker_id: str = DEMO_WORKER_ID,
) -> db.Expense:
    if isinstance(amount_thb, bool) or not isinstance(amount_thb, int) or not 1 <= amount_thb <= MAX_AMOUNT:
        raise LedgerError("The amount must be a whole number of baht from 1 to 10,000,000.")
    today = clock.today_bkk(session)
    try:
        day = date.fromisoformat(spent_on) if spent_on else today
    except (TypeError, ValueError) as exc:
        raise LedgerError("The date must look like 2026-11-03.") from exc
    if day > today:
        raise LedgerError("An expense cannot be dated in the future.")
    label = " ".join(str(label or categorise(raw_text)).split())[:80] or OTHER
    expense = db.Expense(
        id=db.new_id("ex"),
        worker_id=worker_id,
        label=label,
        amount_thb=amount_thb,
        spent_on=day.isoformat(),
        raw_text=(raw_text or None) and str(raw_text)[:500],
        created_at=clock.now_iso(session),
    )
    session.add(expense)
    session.flush()
    return expense


def remove_expense(session: Session, expense_id: str, worker_id: str = DEMO_WORKER_ID) -> Optional[db.Expense]:
    expense = session.get(db.Expense, expense_id) if expense_id else None
    if expense is None or expense.worker_id != worker_id:
        return None
    session.delete(expense)
    session.flush()
    return expense


def expense_to_dict(expense: db.Expense) -> dict:
    return {
        "id": expense.id,
        "date": expense.spent_on,
        "direction": "out",
        "amount_thb": expense.amount_thb,
        "label": expense.label,
        "source": "Self-declared",
        "tier": "self_declared",
        "counted": True,
        "covers_a_period": False,
        "note": expense.raw_text,
        "recorded_at": expense.created_at,
    }


# --- Entries ----------------------------------------------------------------


def _check_range(start: Optional[str], end: Optional[str]) -> None:
    for value in (start, end):
        if value:
            try:
                date.fromisoformat(value)
            except (TypeError, ValueError) as exc:
                raise LedgerError("Dates must look like 2026-11-03.") from exc
    if start and end and start > end:
        raise LedgerError("The start date is after the end date.")


def _account_namer(session: Session, worker_id: str):
    """A function giving the bank account an income line landed in, as
    `(account_id, "KBank ****1234")`, or `(None, None)`. Accounts and statement
    credits are read once, not per line."""
    from lib import accounts  # imported here: accounts imports messages, which imports db

    linked = accounts.accounts(session, worker_id)
    by_id = {a.id: (a.id, accounts.label(a)["en"]) for a in linked}
    by_last4 = {a.last4: (a.id, accounts.label(a)["en"]) for a in linked}
    credit_last4 = {}
    for credit in session.query(db.Credit.id, db.Credit.account_name).join(db.Evidence).filter(db.Evidence.worker_id == worker_id):
        digits = "".join(ch for ch in (credit.account_name or "") if ch.isdigit())[-4:]
        credit_last4[credit.id] = digits

    def name(line: db.IncomeLine) -> tuple[Optional[str], Optional[str]]:
        if line.account_id:
            return by_id.get(line.account_id, (None, None))
        if line.matched_credit_id:
            return by_last4.get(credit_last4.get(line.matched_credit_id, ""), (None, None))
        return None, None

    return name


def entries(
    session: Session,
    worker_id: str = DEMO_WORKER_ID,
    *,
    start: Optional[str] = None,
    end: Optional[str] = None,
    direction: Optional[str] = None,
    account_id: Optional[str] = None,
) -> list[dict]:
    """Every movement in and out, oldest first. Dates are inclusive `YYYY-MM-DD`.

    With `account_id`, only money in that landed in that bank account. Expenses are
    left out then: the owner types them, so they belong to no account."""
    _check_range(start, end)
    if direction not in (None, "in", "out"):
        raise LedgerError("direction must be 'in' or 'out'.")
    items: list[dict] = []
    account_of = _account_namer(session, worker_id)
    if direction in (None, "in"):
        query = session.query(db.IncomeLine).filter(db.IncomeLine.worker_id == worker_id)
        if start:
            query = query.filter(db.IncomeLine.earned_on >= start)
        if end:
            query = query.filter(db.IncomeLine.earned_on <= end)
        for line in query.all():
            items.append(
                {
                    "id": line.id,
                    "date": line.earned_on,
                    "direction": "in",
                    "amount_thb": line.amount_thb,
                    "label": line.label,
                    "source": passport_lib.source_name(line),
                    "tier": line.tier,
                    "counted": bool(line.counted),
                    "covers_a_period": capture.is_statement_for_a_period(line),
                    "note": line.match_reason or None,
                    "recorded_at": line.created_at,
                    **dict(zip(("account_id", "account"), account_of(line))),
                }
            )
    if direction in (None, "out") and not account_id:
        query = session.query(db.Expense).filter(db.Expense.worker_id == worker_id)
        if start:
            query = query.filter(db.Expense.spent_on >= start)
        if end:
            query = query.filter(db.Expense.spent_on <= end)
        items.extend(expense_to_dict(expense) for expense in query.all())
    if account_id:
        items = [item for item in items if item.get("account_id") == account_id]
    items.sort(key=lambda item: (item["date"], item["recorded_at"] or "", item["id"]))
    return items


def totals(items: list[dict], *, daily_view: bool = False) -> dict:
    """Money in, out and net for a list of entries.

    Only counted income is included (a flagged line is never counted). With
    `daily_view`, an entry that sums up a longer period (a monthly app statement)
    is left out, because its whole amount lands on one date.
    """
    money_in = verified = money_out = count = statements = 0
    for item in items:
        if item["direction"] == "in":
            if not item["counted"]:
                continue
            if daily_view and item["covers_a_period"]:
                statements += item["amount_thb"]
                continue
            money_in += item["amount_thb"]
            if item["tier"] in VERIFIED_TIERS:
                verified += item["amount_thb"]
        else:
            money_out += item["amount_thb"]
        count += 1
    return {
        "in_thb": money_in,
        "out_thb": money_out,
        "net_thb": money_in - money_out,
        "verified_in_thb": verified,
        "entries": count,
        # Income dated in this range that sums up a longer period (monthly app
        # statements). Left out of in/net here, and counted in the monthly figures.
        "statements_thb": statements,
    }


def _period_key(day: str, by: str) -> str:
    if by == "month":
        return day[:7]
    if by == "week":
        parsed = date.fromisoformat(day)
        return (parsed - timedelta(days=parsed.weekday())).isoformat()  # the Monday that starts the week
    return day


def periods(session: Session, worker_id: str = DEMO_WORKER_ID, by: str = "month", items: Optional[list[dict]] = None) -> list[dict]:
    """The whole history grouped by day, week or month, oldest first."""
    if by not in ("day", "week", "month"):
        raise LedgerError("by must be 'day', 'week' or 'month'.")
    items = entries(session, worker_id) if items is None else items
    grouped: dict[str, list[dict]] = {}
    for item in items:
        try:
            grouped.setdefault(_period_key(item["date"], by), []).append(item)
        except ValueError:
            logger.warning("Ledger entry %s has an unreadable date and was left out of the %s view", item["id"], by)
    # A monthly statement belongs in monthly totals, not in a day or a week.
    return [{"period": key, **totals(group, daily_view=(by != "month"))} for key, group in sorted(grouped.items())]


def snapshot(session: Session, worker_id: str = DEMO_WORKER_ID, items: Optional[list[dict]] = None) -> dict:
    """Today, the last seven days, the month so far and all time, on the demo clock."""
    items = entries(session, worker_id) if items is None else items
    today = clock.today_bkk(session)
    today_iso = today.isoformat()
    week_start = (today - timedelta(days=6)).isoformat()
    month = today_iso[:7]

    def between(first: str, last: str) -> list[dict]:
        return [item for item in items if first <= item["date"] <= last]

    return {
        "as_of": today_iso,
        "today": totals(between(today_iso, today_iso), daily_view=True),
        "last_7_days": {"from": week_start, "to": today_iso, **totals(between(week_start, today_iso), daily_view=True)},
        "month_to_date": {"month": month, **totals([item for item in items if item["date"][:7] == month])},
        "all_time": totals(items),
    }


# --- Exports ----------------------------------------------------------------

_FIELDS = ["date", "direction", "amount_thb", "label", "source", "tier", "counted", "covers_a_period", "note", "account", "recorded_at", "id"]


def to_jsonl(items: list[dict]) -> str:
    """One JSON object per line, oldest first: the form most AI tools read directly."""
    return "".join(json.dumps({field: item.get(field) for field in _FIELDS}, ensure_ascii=False) + "\n" for item in items)


def to_csv(items: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for item in items:
        row = {field: item.get(field) for field in _FIELDS}
        # A leading =, +, - or @ in a text cell is read as a formula by spreadsheets.
        for field in ("label", "source", "note"):
            value = row.get(field)
            if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
                row[field] = "'" + value
        writer.writerow(row)
    return buffer.getvalue()


def _breakdown(items: list[dict], direction: str) -> list[dict]:
    sums: dict[str, int] = {}
    for item in items:
        if item["direction"] != direction or (direction == "in" and not item["counted"]):
            continue
        sums[item["label"]] = sums.get(item["label"], 0) + item["amount_thb"]
    return [{"label": label, "amount_thb": amount} for label, amount in sorted(sums.items(), key=lambda kv: -kv[1])]


def _accounts_for_ai(session: Session, worker_id: str) -> list[dict]:
    from lib import accounts

    return [
        {"account": accounts.label(a)["en"], "nickname": a.nickname, "default_for_qr": bool(a.is_default), "shown_on_qr": bool(a.on_qr)}
        for a in accounts.accounts(session, worker_id)
    ]


def _by_account(items: list[dict]) -> list[dict]:
    sums: dict[str, int] = {}
    for item in items:
        if item["direction"] == "in" and item.get("counted") and item.get("account"):
            sums[item["account"]] = sums.get(item["account"], 0) + item["amount_thb"]
    return [{"account": name, "in_thb": amount} for name, amount in sorted(sums.items(), key=lambda kv: -kv[1])]


def ai_context(session: Session, worker_id: str = DEMO_WORKER_ID, recent: int = 40) -> dict:
    """One compact, self-explaining document about the owner's money, for a model.

    Everything in it comes from the ledger. A model answering from this document
    should use only these numbers; the chat checks that it does.
    """
    items = entries(session, worker_id)
    worker = session.get(db.Worker, worker_id)
    today = clock.today_bkk(session)
    month_ago = (today - timedelta(days=29)).isoformat()
    last_30 = [item for item in items if month_ago <= item["date"] <= today.isoformat()]
    return {
        "generated_at": clock.now_iso(session),
        "owner": worker.display_name if worker else "",
        "currency": "THB",
        "timezone": config.TIMEZONE,
        "notes": [
            "All amounts are whole Thai baht. Dates are YYYY-MM-DD in Thailand time.",
            "Money in counts only lines with counted=true. A flagged line is a possible issue and is not counted.",
            "Tiers bank_verified and payment_verified are verified; the other tiers are reported by the owner or a platform.",
            "Money out is self-declared by the owner. Net is money in minus money out, not verified profit.",
            "Entries with covers_a_period=true sum up a longer period (a monthly app statement) and are left out of daily and weekly figures.",
            "This is a prototype on synthetic data. It is not a credit decision and not financial advice.",
        ],
        **snapshot(session, worker_id, items),
        "by_month": periods(session, worker_id, "month", items),
        "by_week": periods(session, worker_id, "week", items)[-12:],
        "by_day_last_14": periods(session, worker_id, "day", [i for i in items if i["date"] >= (today - timedelta(days=13)).isoformat()]),
        "income_by_source_last_30_days": _breakdown(last_30, "in"),
        "bank_accounts": _accounts_for_ai(session, worker_id),
        "income_by_account_last_30_days": _by_account(last_30),
        "expenses_by_category_last_30_days": _breakdown(last_30, "out"),
        "recent_entries": [{field: item.get(field) for field in _FIELDS} for item in items[-recent:]],
        "full_history": {"entries": len(items), "first_date": items[0]["date"] if items else None, "json_lines": "/api/ledger.jsonl", "csv": "/api/ledger.csv", "api": "/api/ledger"},
    }


def _write_if_changed(path, text: str) -> bool:
    data = text.encode("utf-8")  # bytes, so line endings are compared and kept exactly
    try:
        if path.exists() and path.read_bytes() == data:
            return False
    except OSError:
        pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)  # atomic: a reader never sees a half-written file
    return True


def export_files(session: Session, worker_id: str = DEMO_WORKER_ID) -> dict:
    """Refresh `instance/ledger/ledger.jsonl`, `ledger.csv` and `ai_context.json`.

    Called by the scheduler every minute and after changes, so tools that read
    files see current data. Files are only rewritten when their content changes.
    """
    folder = config.INSTANCE_DIR / "ledger"
    folder.mkdir(parents=True, exist_ok=True)
    items = entries(session, worker_id)
    context = ai_context(session, worker_id)
    stable = {key: value for key, value in context.items() if key != "generated_at"}
    previous = folder / "ai_context.json"
    context_changed = True
    try:
        if previous.exists():
            old = json.loads(previous.read_text(encoding="utf-8"))
            context_changed = {k: v for k, v in old.items() if k != "generated_at"} != stable
    except (OSError, ValueError):
        context_changed = True
    changed = {
        "ledger.jsonl": _write_if_changed(folder / "ledger.jsonl", to_jsonl(items)),
        "ledger.csv": _write_if_changed(folder / "ledger.csv", to_csv(items)),
        "ai_context.json": context_changed
        and _write_if_changed(previous, json.dumps(context, ensure_ascii=False, indent=2) + "\n"),
    }
    return {"folder": str(folder), "entries": len(items), "changed": [name for name, did in changed.items() if did]}
