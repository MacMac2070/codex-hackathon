"""Taking payments: our app's side of the payment gateway.

Two jobs:

1. `request_payment` asks the gateway for a QR and shows it in the chat.
2. `handle_webhook` receives the gateway's "payment complete" notification and
   records the income by itself, as payment-verified. This is the hands-free
   route: the owner never types the sale and never sends a statement for it.

The notification is not trusted on its own. Its signature is checked against the
raw body, the charge is confirmed with the gateway, the amounts must agree, and a
charge is only ever recorded once, however many times the notification arrives.

The gateway here is simulated (`lib.gateway`). This module is written so a real
provider can replace it by changing only the signature check and payload names.
"""
from __future__ import annotations

import hmac
import json
import logging
from typing import Optional

from sqlalchemy.orm import Session

from lib import capture, clock, db, gateway, messages
from lib.messages import B
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.payments")


class PaymentError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


# --- Asking for a payment ---------------------------------------------------


def request_payment(session: Session, amount_thb: int, worker_id: str = DEMO_WORKER_ID) -> dict:
    """Create a charge at the gateway and show its QR in the chat."""
    worker = session.get(db.Worker, worker_id)
    if worker is None or not worker.consented_at:
        raise PaymentError(409, "Please agree to the consent message in chat first.")
    try:
        charge = gateway.create_charge(session, amount_thb, worker_id)
    except gateway.GatewayError as exc:
        raise PaymentError(exc.status_code, exc.message) from exc
    details = gateway.charge_to_dict(session, charge)
    messages.post(
        session,
        "bot",
        "payment_request",
        {
            "charge_id": charge.id,
            "amount_thb": charge.amount_thb,
            "qr_url": details["qr_url"],
            "pay_url": details["pay_url"],
            "expires_at": charge.expires_at,
            "status": "waiting",
            "title": B("ให้ลูกค้าสแกนเพื่อจ่าย", "Ask the customer to scan and pay"),
            "note": B(
                "เมื่อลูกค้าจ่ายแล้ว ฉันจะบันทึกรายได้ให้เองทันที ไม่ต้องพิมพ์อะไร (เกตเวย์ชำระเงินจำลอง)",
                "When the customer pays, I record the income straight away. Nothing to type. (Simulated payment gateway.)",
            ),
        },
        worker_id,
    )
    return details


def _mark_request(session: Session, charge_id: str, status: str) -> None:
    for message in session.query(db.ChatMessage).filter_by(kind="payment_request").all():
        if message.payload.get("charge_id") == charge_id and message.payload.get("status") != status:
            message.payload = {**message.payload, "status": status}
    session.flush()


# --- Receiving the gateway's notification -----------------------------------


def verify_signature(body: bytes, signature: Optional[str]) -> bool:
    """Check the notification against the raw request body. Constant-time compare."""
    if not signature:
        return False
    try:
        return hmac.compare_digest(gateway.sign(body), signature.strip())
    except (TypeError, ValueError):
        return False


def handle_webhook(body: bytes, signature: Optional[str]) -> dict:
    """Process one "payment complete" notification. Opens its own transaction.

    Raises PaymentError: 400 for a bad signature or body, 404 for an unknown
    charge, 409 when the gateway does not confirm the payment or the amounts
    differ. A notification that was already handled returns quietly.
    """
    if not verify_signature(body, signature):
        raise PaymentError(400, "Invalid webhook signature.")
    try:
        event = json.loads(body)
        event_type = event["type"]
        data = event["data"]
        charge_id = str(data["charge_id"])
        claimed_amount = data["amount_thb"]
    except (ValueError, KeyError, TypeError) as exc:
        raise PaymentError(400, "The webhook body is not a valid payment event.") from exc
    if event_type != "charge.complete":
        return {"ok": True, "ignored": event_type}

    with db.session_scope() as session:
        # Confirm with the gateway instead of trusting the notification alone.
        # (With a real provider this is an API call, made before the transaction.)
        charge = gateway.confirm(session, charge_id)
        if charge is None:
            raise PaymentError(404, "The gateway does not know this charge.")
        if charge.status != "successful":
            raise PaymentError(409, "The gateway does not show this charge as paid.")
        if isinstance(claimed_amount, bool) or claimed_amount != charge.amount_thb:
            raise PaymentError(409, "The amount in the notification does not match the charge.")

        already = (
            session.query(db.IncomeLine)
            .filter_by(worker_id=charge.worker_id, source_type="promptpay", line_ref=charge.id)
            .first()
        )
        if already is not None:
            return {"ok": True, "duplicate": True, "line_id": already.id}

        line = capture.record_payment(
            session,
            charge.amount_thb,
            charge.payer_name,
            worker_id=charge.worker_id,
            reference=charge.id,
        )
        _mark_request(session, charge.id, "paid")
        logger.info("Recorded gateway payment %s as line %s at %s", charge.id, line.id, clock.now_iso(session))
        return {"ok": True, "line_id": line.id}
