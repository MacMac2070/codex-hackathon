"""A simulated payment gateway.

This module plays the part of an outside payment provider: it issues a QR for a
payment request ("charge"), lets a customer pay it on a pretend banking screen,
and then notifies our app with a signed webhook, exactly as a real provider would.

It is a stand-in so the whole flow can be shown with no accounts. It moves no
money, is not a payment service, and is labelled "simulated" wherever it appears.
Our app's own side of the fence is `lib.payments`; the two only talk through the
webhook (`deliver` below) and the charge lookup a real provider's API would offer.
To use a real gateway, point it at `POST /webhook/payment` and adapt
`lib.payments.handle_webhook` to its payload and signature scheme.

Besides a one-off QR for a charge the owner asks for, the gateway gives the
stall a standing QR (`pay_stall`): the customer keys in the amount and the owner
does nothing. Each step it takes is noted in `lib.gateway_log` so the page at
/gateway can show it.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import random
import secrets
import threading
from datetime import timedelta
from typing import Optional

from sqlalchemy.orm import Session

from lib import accounts, clock, config, db, gateway_log
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("ruam.gateway")

CHARGE_TTL_MINUTES = 15
MAX_CHARGE_THB = 100_000
SIGNATURE_HEADER = "X-Gateway-Signature"

# The stall's standing QR: one-tap amounts on the customer's screen, and invented
# names for customers who do not give one.
STALL_PRESETS_THB = (20, 40, 60, 80, 120)
_PAYERS = ("Khun Ploy", "Khun Nat", "Khun Somsak", "Khun Mai", "Khun Arthit", "Khun Fah")
# What a forged notification claims was paid (see `send_forged`).
FORGED_AMOUNT_THB = 50_000

_secret_lock = threading.Lock()
_secret_cache: dict[str, str] = {}


class GatewayError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


# --- Webhook signing --------------------------------------------------------


def webhook_secret() -> str:
    """The secret shared by the gateway and our app. Created on first use."""
    if config.GATEWAY_WEBHOOK_SECRET:
        return config.GATEWAY_WEBHOOK_SECRET
    path = config.KEY_DIR / "gateway_webhook_secret"
    with _secret_lock:
        cached = _secret_cache.get(str(path))
        if cached:
            return cached
        if path.exists():
            secret = path.read_text(encoding="utf-8").strip()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            secret = secrets.token_hex(32)
            path.write_text(secret, encoding="utf-8")
            os.chmod(path, 0o600)
        _secret_cache[str(path)] = secret
        return secret


def sign(body: bytes) -> str:
    """HMAC-SHA256 of the raw body, as hex."""
    return hmac.new(webhook_secret().encode("utf-8"), body, hashlib.sha256).hexdigest()


# --- Charges ----------------------------------------------------------------


def create_charge(
    session: Session,
    amount_thb: int,
    worker_id: str = DEMO_WORKER_ID,
    *,
    via: str = "owner_request",
    account_id: Optional[str] = None,
) -> db.Charge:
    """Open a charge. `via` says where it came from, for the step log only:
    `owner_request` (the owner asked for a QR in chat) or `stall_qr` (a customer
    scanned the stall's standing QR).

    The money goes into `account_id`, or the owner's default account when it is
    not given. With no account linked at all the charge still works."""
    if isinstance(amount_thb, bool) or not isinstance(amount_thb, int) or not 1 <= amount_thb <= MAX_CHARGE_THB:
        raise GatewayError(422, f"The amount must be a whole number of baht from 1 to {MAX_CHARGE_THB:,}.")
    if account_id:
        account = accounts.get(session, account_id, worker_id)
        if account is None:
            raise GatewayError(422, "That bank account is not linked.")
    else:
        account = accounts.default(session, worker_id)
    now = clock.now(session)
    charge = db.Charge(
        id=db.new_id("chrg", 12),
        worker_id=worker_id,
        amount_thb=amount_thb,
        status="pending",
        created_at=clock.iso(now),
        expires_at=clock.iso(now + timedelta(minutes=CHARGE_TTL_MINUTES)),
        account_id=account.id if account else None,
    )
    session.add(charge)
    session.flush()
    gateway_log.record(
        session, "charge_created", charge_id=charge.id, amount_thb=charge.amount_thb, worker_id=worker_id, via=via
    )
    return charge


def get_charge(session: Session, charge_id: str) -> db.Charge:
    """Look a charge up, expiring it first if its time has passed."""
    charge = session.get(db.Charge, charge_id) if charge_id else None
    if charge is None:
        raise GatewayError(404, "This payment request does not exist.")
    if charge.status == "pending" and charge.expires_at <= clock.now_iso(session):
        charge.status = "expired"
        session.flush()
    return charge


def pay_url(charge_id: str) -> str:
    return f"{config.BASE_URL}/pay/{charge_id}"


def charge_to_dict(session: Session, charge: db.Charge) -> dict:
    worker = session.get(db.Worker, charge.worker_id)
    return {
        "id": charge.id,
        "amount_thb": charge.amount_thb,
        "currency": "THB",
        "status": charge.status,
        "merchant_name": worker.display_name if worker else "",
        "payer_name": charge.payer_name,
        "created_at": charge.created_at,
        "expires_at": charge.expires_at,
        "paid_at": charge.paid_at,
        "qr_url": f"/api/gateway/charges/{charge.id}/qr.svg",
        "pay_url": pay_url(charge.id),
        "account": _account_dict(session, charge.account_id, charge.worker_id),
        "simulated": True,
    }


def _account_dict(session: Session, account_id: Optional[str], worker_id: str) -> Optional[dict]:
    account = accounts.get(session, account_id, worker_id)
    return accounts.to_dict(account) if account else None


def _qr(link: str) -> bytes:
    import segno

    buffer = io.BytesIO()
    segno.make(link, error="m").save(buffer, kind="svg", scale=8, border=2, dark="#12202b")
    return buffer.getvalue()


def qr_svg(charge_id: str) -> bytes:
    """A QR code that opens the customer's payment screen for this charge."""
    return _qr(pay_url(charge_id))


def build_event(charge: db.Charge) -> dict:
    return {
        "id": f"evt_{charge.id}",
        "type": "charge.complete",
        "created_at": charge.paid_at,
        "data": {
            "charge_id": charge.id,
            "amount_thb": charge.amount_thb,
            "currency": "THB",
            "status": charge.status,
            "paid_at": charge.paid_at,
            "payer_name": charge.payer_name,
            "account_id": charge.account_id,
        },
    }


def pay(session: Session, charge_id: str, payer_name: Optional[str] = None) -> dict:
    """The customer pays (simulated). Returns the event to send to the merchant.

    Paying a charge that is already paid changes nothing and returns the same
    event, so a notification that was lost can simply be sent again.
    """
    charge = get_charge(session, charge_id)
    if charge.status == "expired":
        raise GatewayError(410, "This payment request has expired. Please ask the shop for a new QR code.")
    if charge.status == "pending":
        charge.status = "successful"
        charge.paid_at = clock.now_iso(session)
        charge.payer_name = (payer_name or "Customer").strip()[:40] or "Customer"
        session.flush()
        gateway_log.record(
            session,
            "charge_paid",
            charge_id=charge.id,
            amount_thb=charge.amount_thb,
            worker_id=charge.worker_id,
            payer_name=charge.payer_name,
        )
    return build_event(charge)


def confirm(session: Session, charge_id: str) -> Optional[db.Charge]:
    """What a merchant gets by asking the gateway about a charge (a real provider's
    "retrieve charge" call). Returns None when the charge does not exist."""
    return session.get(db.Charge, charge_id) if charge_id else None


def latest_paid(session: Session, worker_id: str = DEMO_WORKER_ID) -> Optional[db.Charge]:
    """The most recently paid charge, or None when nothing has been paid yet."""
    return (
        session.query(db.Charge)
        .filter_by(worker_id=worker_id, status="successful")
        .order_by(db.Charge.paid_at.desc(), db.Charge.created_at.desc())
        .first()
    )


# --- The stall's standing QR ------------------------------------------------
#
# The printed QR that stands on a market stall. It never changes: the customer
# scans it, keys in the amount and pays. The owner asks for nothing and taps
# nothing; the income reaches the app through the same signed webhook as before.


def stall_url() -> str:
    return f"{config.BASE_URL}/stall"


def stall_qr_svg(account_id: Optional[str] = None) -> bytes:
    """The stall's standing QR: it opens the customer's payment screen for the stall,
    paying into `account_id` when one is given (one standee QR per account)."""
    return _qr(stall_url() + (f"?account={account_id}" if account_id else ""))


def _stall_is_open(session: Session, worker_id: str) -> bool:
    """The standing QR is live once the owner has agreed to income being recorded,
    the same condition `lib.payments.request_payment` puts on a one-off QR."""
    worker = session.get(db.Worker, worker_id)
    return bool(worker and worker.consented_at)


def stall_to_dict(session: Session, worker_id: str = DEMO_WORKER_ID) -> dict:
    worker = session.get(db.Worker, worker_id)
    return {
        "merchant_name": worker.display_name if worker else "",
        "accepting": _stall_is_open(session, worker_id),
        "currency": "THB",
        "presets_thb": list(STALL_PRESETS_THB),
        "max_amount_thb": MAX_CHARGE_THB,
        "accounts": [accounts.to_dict(a) for a in accounts.on_qr(session, worker_id)],
        "qr_url": "/api/gateway/stall/qr.svg",
        "pay_url": stall_url(),
        "simulated": True,
    }


def pay_stall(
    session: Session,
    amount_thb: int,
    payer_name: Optional[str] = None,
    worker_id: str = DEMO_WORKER_ID,
    account_id: Optional[str] = None,
) -> dict:
    """A customer scans the standing QR, keys in the amount and pays (simulated).

    `account_id` is the account of the QR they scanned; it must be one the owner
    shows on the QR. Without it the payment goes into the default account.

    The gateway opens the charge and takes the payment in one go. Returns the
    event to send to the merchant, exactly as `pay` does. The amount has the
    same limits as any other charge.
    """
    if not _stall_is_open(session, worker_id):
        raise GatewayError(409, "This stall is not taking QR payments yet.")
    if account_id and account_id not in {a.id for a in accounts.on_qr(session, worker_id)}:
        raise GatewayError(422, "This QR is not shown at the stall any more. Please scan the stall's QR again.")
    charge = create_charge(session, amount_thb, worker_id, via="stall_qr", account_id=account_id)
    return pay(session, charge.id, payer_name or random.choice(_PAYERS))


# --- Webhook delivery -------------------------------------------------------


def encode_event(event: dict) -> bytes:
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _post(body: bytes, signature: str) -> dict:
    """Hand one notification to the merchant's webhook and return its answer.

    With GATEWAY_WEBHOOK_URL set, the notification goes over real HTTP; otherwise
    the handler is called directly with the very same bytes. A refusal is raised:
    `lib.payments.PaymentError` when called directly, an HTTP status error over HTTP.
    """
    if config.GATEWAY_WEBHOOK_URL:
        import httpx

        response = httpx.post(
            config.GATEWAY_WEBHOOK_URL,
            content=body,
            headers={SIGNATURE_HEADER: signature, "Content-Type": "application/json"},
            timeout=5,
        )
        response.raise_for_status()
        return response.json()
    from lib import payments

    return payments.handle_webhook(body, signature)


def deliver(event: dict, *, resend: bool = False) -> dict:
    """Send the signed notification to the merchant's webhook.

    Call this with NO database transaction open: the handler opens its own, and
    the step log is written in one of its own too. `resend` only marks the step
    in the log as a repeat of a notification that was sent before.
    """
    body = encode_event(event)
    signature = sign(body)
    data = event.get("data") or {}
    gateway_log.record_alone(
        "webhook_sent",
        charge_id=data.get("charge_id"),
        amount_thb=data.get("amount_thb"),
        event_id=event.get("id"),
        signature=gateway_log.short_signature(signature),
        resend=True if resend else None,
    )
    return _post(body, signature)


# --- Demo: a notification that did not come from the gateway -----------------


def _refusal_status(exc: Exception) -> Optional[int]:
    """The HTTP status a webhook refusal carried, whichever way it was delivered."""
    from lib import payments

    if isinstance(exc, payments.PaymentError):
        return exc.status_code
    return getattr(getattr(exc, "response", None), "status_code", None)


def send_forged() -> dict:
    """Send the merchant's webhook a notification the gateway never issued (demo).

    This is what a stranger who has found the webhook address might try: a
    well-formed "payment complete" event for a charge that was never made,
    signed with a key that is not the shared secret. It goes down the same road
    as a real notification. Returns the status the webhook answered with, which
    should be 401.

    Call this with NO database transaction open.
    """
    now = clock.now_iso()
    charge_id = db.new_id("chrg", 12)
    event = {
        "id": f"evt_{charge_id}",
        "type": "charge.complete",
        "created_at": now,
        "data": {
            "charge_id": charge_id,
            "amount_thb": FORGED_AMOUNT_THB,
            "currency": "THB",
            "status": "successful",
            "paid_at": now,
            "payer_name": "Customer",
        },
    }
    body = encode_event(event)
    signature = hmac.new(secrets.token_bytes(32), body, hashlib.sha256).hexdigest()
    gateway_log.record_alone(
        "webhook_sent",
        charge_id=charge_id,
        amount_thb=FORGED_AMOUNT_THB,
        event_id=event["id"],
        signature=gateway_log.short_signature(signature),
        forged=True,
    )
    try:
        _post(body, signature)
        status_code = 200
    except Exception as exc:  # noqa: BLE001 - a refusal is the expected answer; anything else is raised again
        status_code = _refusal_status(exc)
        if status_code is None:
            raise
    return {
        "status_code": status_code,
        "charge_id": charge_id,
        "amount_thb": FORGED_AMOUNT_THB,
        "signature": gateway_log.short_signature(signature),
    }
