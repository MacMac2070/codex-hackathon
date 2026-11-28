"""The owner's bank accounts (lib/accounts.py): link several, choose the default
account for QR payments, and which accounts the stall's standee shows."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from lib import accounts, db
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["accounts"])


class LinkBody(BaseModel):
    bank: str = Field(min_length=2, max_length=10)
    last4: str = Field(min_length=4, max_length=8)
    promptpay_kind: str = "phone"
    promptpay_last4: Optional[str] = Field(default=None, max_length=8)
    nickname: Optional[str] = Field(default=None, max_length=40)


class ChangeBody(BaseModel):
    is_default: Optional[bool] = None
    on_qr: Optional[bool] = None
    nickname: Optional[str] = Field(default=None, max_length=40)


def _raise(exc: accounts.AccountError):
    raise HTTPException(exc.status_code, exc.message) from exc


def _listing(session) -> dict:
    linked = accounts.accounts(session, DEMO_WORKER_ID)
    return {
        "items": [accounts.to_dict(a) for a in linked],
        "banks": [{"code": code, "short": short, "name": {"th": th, "en": en}} for code, (short, th, en) in accounts.BANKS.items()],
        "limits": {"accounts": accounts.MAX_ACCOUNTS, "on_qr": accounts.MAX_ON_QR},
        "simulated": True,
    }


@router.get("/accounts")
def list_accounts():
    with db.session_scope() as session:
        return _listing(session)


@router.post("/accounts", status_code=201)
def link_account(body: LinkBody):
    """Link an account (simulated): only the bank and the last four digits are kept."""
    try:
        with db.session_scope() as session:
            account = accounts.link(
                session,
                bank=body.bank,
                last4=body.last4,
                promptpay_kind=body.promptpay_kind,
                promptpay_last4=body.promptpay_last4,
                nickname=body.nickname,
                worker_id=DEMO_WORKER_ID,
            )
            return accounts.to_dict(account)
    except accounts.AccountError as exc:
        _raise(exc)


@router.patch("/accounts/{account_id}")
def change_account(account_id: str, body: ChangeBody):
    """Make an account the default, show or hide it on the QR, or rename it."""
    try:
        with db.session_scope() as session:
            if body.is_default:
                accounts.set_default(session, account_id, DEMO_WORKER_ID)
            if body.on_qr is not None:
                accounts.set_on_qr(session, account_id, body.on_qr, DEMO_WORKER_ID)
            if body.nickname is not None:
                accounts.rename(session, account_id, body.nickname, DEMO_WORKER_ID)
            return _listing(session)
    except accounts.AccountError as exc:
        _raise(exc)


@router.delete("/accounts/{account_id}")
def unlink_account(account_id: str):
    try:
        with db.session_scope() as session:
            accounts.unlink(session, account_id, DEMO_WORKER_ID)
            return _listing(session)
    except accounts.AccountError as exc:
        _raise(exc)
