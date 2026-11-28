"""The ledger: money in and out, current and historical, for people and for AI.

- `GET /api/ledger` and `/api/ledger/summary` are the history as JSON.
- `GET /api/ledger.jsonl` and `/api/ledger.csv` are the whole ledger as one file.
- `GET /api/ai/context` is one compact document sized for a model.
- `POST /api/expenses` and `DELETE /api/expenses/{id}` record money out.

All of it is computed from the live data on each request, so it is always current.
Like the other owner pages there is no login in this single-user prototype.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from lib import accounts, db, ledger, messages
from lib.messages import money
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["ledger"])

MAX_ENTRIES = 5000


class ExpenseBody(BaseModel):
    amount_thb: int = Field(ge=1, le=ledger.MAX_AMOUNT)
    label: Optional[str] = Field(default=None, max_length=80)
    date: Optional[str] = None
    note: Optional[str] = Field(default=None, max_length=200)


def _fail(exc: ledger.LedgerError):
    raise HTTPException(422, str(exc)) from exc


def _account(session, account: Optional[str]) -> Optional[str]:
    """The linked account to filter by, or None for all accounts. 404 if it is not linked."""
    if not account or account == "all":
        return None
    if accounts.get(session, account, DEMO_WORKER_ID) is None:
        raise HTTPException(404, "That bank account is not linked.")
    return account


@router.get("/ledger")
def get_ledger(
    start: Optional[str] = None,
    end: Optional[str] = None,
    direction: Optional[str] = None,
    limit: int = 500,
    account: Optional[str] = None,
):
    """Entries oldest first, with totals for the range. `limit` keeps the newest N.

    `account=<id>` shows only money in that landed in that account (expenses
    belong to no account); the snapshot then covers that account too."""
    limit = max(1, min(limit, MAX_ENTRIES))
    with db.session_scope() as session:
        account_id = _account(session, account)
        try:
            items = ledger.entries(session, DEMO_WORKER_ID, start=start, end=end, direction=direction, account_id=account_id)
        except ledger.LedgerError as exc:
            _fail(exc)
        everything = ledger.entries(session, DEMO_WORKER_ID, account_id=account_id) if account_id else None
        return {
            "totals": ledger.totals(items),
            "count": len(items),
            "truncated": len(items) > limit,
            "items": items[-limit:],
            "snapshot": ledger.snapshot(session, DEMO_WORKER_ID, everything),
            "account": account_id,
            "accounts": [accounts.to_dict(a) for a in accounts.accounts(session, DEMO_WORKER_ID)],
        }


@router.get("/ledger/summary")
def ledger_summary(by: str = "month", account: Optional[str] = None):
    """The whole history grouped by day, week or month; `account=<id>` for one account."""
    with db.session_scope() as session:
        account_id = _account(session, account)
        items = ledger.entries(session, DEMO_WORKER_ID, account_id=account_id) if account_id else None
        try:
            return {"by": by, "account": account_id, "items": ledger.periods(session, DEMO_WORKER_ID, by, items)}
        except ledger.LedgerError as exc:
            _fail(exc)


@router.get("/ledger.jsonl")
def ledger_jsonl():
    with db.session_scope() as session:
        body = ledger.to_jsonl(ledger.entries(session, DEMO_WORKER_ID))
    return Response(content=body, media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@router.get("/ledger.csv")
def ledger_csv():
    with db.session_scope() as session:
        body = ledger.to_csv(ledger.entries(session, DEMO_WORKER_ID))
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Cache-Control": "no-store", "Content-Disposition": 'attachment; filename="ruam-ledger.csv"'},
    )


@router.get("/ai/context")
def ai_context():
    """One self-explaining document about the owner's money, for a model to read."""
    with db.session_scope() as session:
        return ledger.ai_context(session, DEMO_WORKER_ID)


@router.post("/expenses")
def add_expense(body: ExpenseBody):
    with db.session_scope() as session:
        worker = db.ensure_demo_worker(session)
        if not worker.consented_at:
            raise HTTPException(409, "Please agree to the consent message in chat first.")
        try:
            expense = ledger.add_expense(
                session,
                amount_thb=body.amount_thb,
                spent_on=body.date,
                label=body.label,
                raw_text=body.note,
                worker_id=DEMO_WORKER_ID,
            )
        except ledger.LedgerError as exc:
            _fail(exc)
        name = messages.label_b(expense.label)
        messages.log(
            session,
            "expense_recorded",
            f"บันทึกรายจ่าย {money(expense.amount_thb)} ({name['th']}) จากหน้าเงินเข้าออก",
            f"Recorded an expense of {money(expense.amount_thb)} ({name['en']}) from the ledger page",
            DEMO_WORKER_ID,
            expense_id=expense.id,
        )
        return ledger.expense_to_dict(expense)


@router.delete("/expenses/{expense_id}")
def delete_expense(expense_id: str):
    with db.session_scope() as session:
        expense = ledger.remove_expense(session, expense_id, DEMO_WORKER_ID)
        if expense is None:
            raise HTTPException(404, "This expense does not exist.")
        messages.log(
            session,
            "expense_removed",
            f"ยกเลิกรายจ่าย {money(expense.amount_thb)} ตามที่คุณขอ",
            f"Removed a {money(expense.amount_thb)} expense at your request",
            DEMO_WORKER_ID,
        )
    return {"ok": True}
