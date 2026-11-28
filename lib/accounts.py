"""The owner's bank accounts: link several, choose which one the QR pays into.

Ruam (รวม) means "to combine": an owner with accounts at two or three banks sees
them in one place. Each account is tied to a PromptPay ID (a phone number or ID
card number). The owner picks:

- a default account, which every QR pays into unless they choose otherwise;
- up to three accounts to show on the stall's standee (one is best: PromptPay
  works between all Thai banks, so customers can pay any of them).

Only the bank, the last four digits and the PromptPay ID type are stored. Bank
names are plain text with no logos, and linking is simulated: in real use it
would come through the Bank of Thailand's Your Data consent, or a small test
transfer the owner confirms.
"""
from __future__ import annotations

import re
from typing import Optional

from sqlalchemy import literal_column
from sqlalchemy.orm import Session

from lib import clock, db, messages
from lib.messages import B
from lib.types import DEMO_WORKER_ID

MAX_ACCOUNTS = 6
MAX_ON_QR = 3

#: code -> (short name, full Thai name, full English name)
BANKS: dict[str, tuple[str, str, str]] = {
    "KBANK": ("KBank", "ธนาคารกสิกรไทย", "Kasikornbank"),
    "SCB": ("SCB", "ธนาคารไทยพาณิชย์", "Siam Commercial Bank"),
    "BBL": ("Bangkok Bank", "ธนาคารกรุงเทพ", "Bangkok Bank"),
    "KTB": ("Krungthai", "ธนาคารกรุงไทย", "Krungthai Bank"),
    "BAY": ("Krungsri", "ธนาคารกรุงศรีอยุธยา", "Bank of Ayudhya (Krungsri)"),
    "TTB": ("ttb", "ธนาคารทหารไทยธนชาต", "TMBThanachart Bank (ttb)"),
    "GSB": ("GSB", "ธนาคารออมสิน", "Government Savings Bank"),
    "BAAC": ("BAAC", "ธ.ก.ส.", "Bank for Agriculture and Agricultural Co-operatives"),
}
PROMPTPAY_KINDS = ("phone", "id_card", "none")


class AccountError(ValueError):
    """An account could not be linked or changed. `status_code` suits an HTTP reply."""

    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _digits(value: Optional[str]) -> str:
    return re.sub(r"\D", "", str(value or ""))


def accounts(session: Session, worker_id: str = DEMO_WORKER_ID) -> list[db.BankAccount]:
    """Default first, then in the order they were linked. The demo clock can stand
    still, so SQLite's row number breaks ties in the order they were saved."""
    return (
        session.query(db.BankAccount)
        .filter(db.BankAccount.worker_id == worker_id)
        .order_by(db.BankAccount.is_default.desc(), db.BankAccount.linked_at, literal_column("bank_account.rowid"))
        .all()
    )


def get(session: Session, account_id: Optional[str], worker_id: str = DEMO_WORKER_ID) -> Optional[db.BankAccount]:
    account = session.get(db.BankAccount, account_id) if account_id else None
    return account if account is not None and account.worker_id == worker_id else None


def default(session: Session, worker_id: str = DEMO_WORKER_ID) -> Optional[db.BankAccount]:
    return next((a for a in accounts(session, worker_id) if a.is_default), None)


def on_qr(session: Session, worker_id: str = DEMO_WORKER_ID) -> list[db.BankAccount]:
    return [a for a in accounts(session, worker_id) if a.on_qr]


def label(account: Optional[db.BankAccount]) -> dict:
    """ "KBank ****1234" in both languages (bank short names are the same in both)."""
    if account is None:
        return B("ยังไม่ได้ผูกบัญชี", "No account linked")
    short = BANKS.get(account.bank, (account.bank, account.bank, account.bank))[0]
    text = f"{short} ****{account.last4}"
    return B(text, text)


def to_dict(account: db.BankAccount) -> dict:
    short, th, en = BANKS.get(account.bank, (account.bank, account.bank, account.bank))
    return {
        "id": account.id,
        "bank": account.bank,
        "bank_name": B(th, en),
        "bank_short": short,
        "last4": account.last4,
        "label": label(account)["en"],
        "promptpay_kind": account.promptpay_kind,
        "promptpay_last4": account.promptpay_last4,
        "nickname": account.nickname,
        "is_default": bool(account.is_default),
        "on_qr": bool(account.on_qr),
        "linked_at": account.linked_at,
        "simulated": True,
    }


def link(
    session: Session,
    *,
    bank: str,
    last4: str,
    promptpay_kind: str = "phone",
    promptpay_last4: Optional[str] = None,
    nickname: Optional[str] = None,
    worker_id: str = DEMO_WORKER_ID,
) -> db.BankAccount:
    """Link one account (simulated). The first account becomes the default and goes on the QR."""
    worker = session.get(db.Worker, worker_id)
    if worker is None or not worker.consented_at:
        raise AccountError("Please agree to the consent message in chat first.", 409)
    bank = str(bank or "").strip().upper()
    if bank not in BANKS:
        raise AccountError("Choose a bank from the list.")
    last4 = _digits(last4)
    if len(last4) != 4:
        raise AccountError("Give the last four digits of the account number, and only those.")
    if promptpay_kind not in PROMPTPAY_KINDS:
        raise AccountError("The PromptPay ID must be a phone number, an ID card number, or none.")
    pp_last4 = _digits(promptpay_last4)[-4:] or None
    if promptpay_kind != "none" and (pp_last4 is None or len(pp_last4) != 4):
        raise AccountError("Give the last four digits of the PromptPay phone or ID card number.")
    existing = accounts(session, worker_id)
    if any(a.bank == bank and a.last4 == last4 for a in existing):
        raise AccountError("This account is already linked.", 409)
    if len(existing) >= MAX_ACCOUNTS:
        raise AccountError(f"Up to {MAX_ACCOUNTS} accounts can be linked.", 409)
    first = not existing
    account = db.BankAccount(
        id=db.new_id("acct"),
        worker_id=worker_id,
        bank=bank,
        last4=last4,
        promptpay_kind=promptpay_kind,
        promptpay_last4=pp_last4 if promptpay_kind != "none" else None,
        nickname=(" ".join(str(nickname or "").split())[:40] or None),
        is_default=first,
        on_qr=first,
        linked_at=clock.now_iso(session),
    )
    session.add(account)
    session.flush()
    name = label(account)["en"]
    messages.log(session, "account_linked", f"ผูกบัญชี {name} แล้ว (จำลอง)", f"Linked {name} (simulated)", worker_id, account_id=account.id)
    return account


def set_default(session: Session, account_id: str, worker_id: str = DEMO_WORKER_ID) -> db.BankAccount:
    """Make this the account QR payments go into. It is put on the QR too."""
    account = _need(session, account_id, worker_id)
    for other in accounts(session, worker_id):
        other.is_default = other.id == account.id
    if not account.on_qr:
        _check_room(session, worker_id)
        account.on_qr = True
    session.flush()
    name = label(account)["en"]
    messages.log(session, "account_default", f"เงินจาก QR จะเข้าบัญชี {name}", f"QR payments now go into {name}", worker_id, account_id=account.id)
    return account


def set_on_qr(session: Session, account_id: str, show: bool, worker_id: str = DEMO_WORKER_ID) -> db.BankAccount:
    account = _need(session, account_id, worker_id)
    if show and not account.on_qr:
        _check_room(session, worker_id)
    if not show and account.is_default:
        raise AccountError("The default account always stays on the QR. Choose another default first.", 409)
    account.on_qr = bool(show)
    session.flush()
    return account


def rename(session: Session, account_id: str, nickname: Optional[str], worker_id: str = DEMO_WORKER_ID) -> db.BankAccount:
    account = _need(session, account_id, worker_id)
    account.nickname = " ".join(str(nickname or "").split())[:40] or None
    session.flush()
    return account


def unlink(session: Session, account_id: str, worker_id: str = DEMO_WORKER_ID) -> None:
    """Remove an account. Past payments keep their record; the next account becomes the default."""
    account = _need(session, account_id, worker_id)
    was_default = account.is_default
    name = label(account)["en"]
    session.delete(account)
    session.flush()
    if was_default:
        rest = accounts(session, worker_id)
        if rest:
            rest[0].is_default = True
            rest[0].on_qr = True
            session.flush()
    messages.log(session, "account_unlinked", f"ยกเลิกการผูกบัญชี {name}", f"Unlinked {name}", worker_id)


def _need(session: Session, account_id: str, worker_id: str) -> db.BankAccount:
    account = get(session, account_id, worker_id)
    if account is None:
        raise AccountError("That account is not linked.", 404)
    return account


def _check_room(session: Session, worker_id: str) -> None:
    if len(on_qr(session, worker_id)) >= MAX_ON_QR:
        raise AccountError(f"Up to {MAX_ON_QR} accounts can be shown on the QR. Customers find one easiest.", 409)


def resolve(session: Session, text: Optional[str], worker_id: str = DEMO_WORKER_ID) -> Optional[db.BankAccount]:
    """Find a linked account from words like "SCB", "kasikorn", "the shop account" or "5521"."""
    words = str(text or "").strip().lower()
    if not words:
        return None
    for account in accounts(session, worker_id):
        short, th, en = BANKS.get(account.bank, (account.bank, "", ""))
        names = {account.bank.lower(), short.lower(), en.lower(), th, account.last4}
        names |= {part for part in en.lower().replace("(", " ").replace(")", " ").split() if len(part) > 3 and part != "bank"}
        if account.nickname:
            names.add(account.nickname.lower())
        if any(name and name in words for name in names):
            return account
    return None


def account_for_line(session: Session, line: db.IncomeLine) -> Optional[db.BankAccount]:
    """Where an income line's money landed: the account it was paid into, or the
    linked account whose statement verified it (matched by the last four digits)."""
    if line.account_id:
        return get(session, line.account_id, line.worker_id)
    if line.matched_credit_id:
        credit = session.get(db.Credit, line.matched_credit_id)
        digits = _digits(credit.account_name if credit else "")[-4:]
        if len(digits) == 4:
            return next((a for a in accounts(session, line.worker_id) if a.last4 == digits), None)
    return None


def money_in_by_account(session: Session, worker_id: str = DEMO_WORKER_ID, start: Optional[str] = None, end: Optional[str] = None) -> list[dict]:
    """Counted income per linked account, largest first. Lines with no known account are left out."""
    query = session.query(db.IncomeLine).filter(db.IncomeLine.worker_id == worker_id, db.IncomeLine.counted.is_(True))
    if start:
        query = query.filter(db.IncomeLine.earned_on >= start)
    if end:
        query = query.filter(db.IncomeLine.earned_on <= end)
    sums: dict[str, int] = {}
    for line in query.all():
        account = account_for_line(session, line)
        if account is not None:
            sums[account.id] = sums.get(account.id, 0) + line.amount_thb
    by_id = {a.id: a for a in accounts(session, worker_id)}
    return [
        {"account_id": account_id, "label": label(by_id[account_id])["en"], "in_thb": amount}
        for account_id, amount in sorted(sums.items(), key=lambda kv: -kv[1])
    ]
