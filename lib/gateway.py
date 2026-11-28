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
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import secrets
import threading
from datetime import timedelta
from typing import Optional

from sqlalchemy.orm import Session

from lib import clock, config, db
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.gateway")

CHARGE_TTL_MINUTES = 15
MAX_CHARGE_THB = 100_000
SIGNATURE_HEADER = "X-Gateway-Signature"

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


def create_charge(session: Session, amount_thb: int, worker_id: str = DEMO_WORKER_ID) -> db.Charge:
    if isinstance(amount_thb, bool) or not isinstance(amount_thb, int) or not 1 <= amount_thb <= MAX_CHARGE_THB:
        raise GatewayError(422, f"The amount must be a whole number of baht from 1 to {MAX_CHARGE_THB:,}.")
    now = clock.now(session)
    charge = db.Charge(
        id=db.new_id("chrg", 12),
        worker_id=worker_id,
        amount_thb=amount_thb,
        status="pending",
        created_at=clock.iso(now),
        expires_at=clock.iso(now + timedelta(minutes=CHARGE_TTL_MINUTES)),
    )
    session.add(charge)
    session.flush()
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
        "simulated": True,
    }


def qr_svg(charge_id: str) -> bytes:
    """A QR code that opens the customer's payment screen for this charge."""
    import segno

    buffer = io.BytesIO()
    segno.make(pay_url(charge_id), error="m").save(buffer, kind="svg", scale=8, border=2, dark="#12202b")
    return buffer.getvalue()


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
    return build_event(charge)


def confirm(session: Session, charge_id: str) -> Optional[db.Charge]:
    """What a merchant gets by asking the gateway about a charge (a real provider's
    "retrieve charge" call). Returns None when the charge does not exist."""
    return session.get(db.Charge, charge_id) if charge_id else None


# --- Webhook delivery -------------------------------------------------------


def encode_event(event: dict) -> bytes:
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def deliver(event: dict) -> dict:
    """Send the signed notification to the merchant's webhook.

    Call this with NO database transaction open: the handler opens its own.
    With GATEWAY_WEBHOOK_URL set, the notification goes over real HTTP; otherwise
    the handler is called directly with the very same signed bytes.
    """
    body = encode_event(event)
    signature = sign(body)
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
