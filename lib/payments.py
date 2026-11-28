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

from lib import capture, clock, config, db, gateway, gateway_log, messages
from lib.messages import B
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("ruam.payments")


class PaymentError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


# --- Asking for a payment ---------------------------------------------------


def request_payment(session: Session, amount_thb: int, worker_id: str = DEMO_WORKER_ID, account_id: Optional[str] = None) -> dict:
    """Create a charge at the gateway and show its QR in the chat. The money goes into
    `account_id`, or the default account; the card offers a switch to the others."""
    from lib import accounts  # imported here: accounts imports messages, as this module does

    worker = session.get(db.Worker, worker_id)
    if worker is None or not worker.consented_at:
        raise PaymentError(409, "Please agree to the consent message in chat first.")
    try:
        charge = gateway.create_charge(session, amount_thb, worker_id, account_id=account_id)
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
            "account": accounts.label(accounts.get(session, charge.account_id, worker_id)) if charge.account_id else None,
            "switch": [
                {"account_id": other.id, "label": accounts.label(other)}
                for other in accounts.accounts(session, worker_id)
                if other.id != charge.account_id
            ][:2],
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


def _claimed(body: bytes) -> tuple[Optional[str], Optional[int]]:
    """The charge and amount a notification claims, for the step log only.

    Used when the signature did not match, so nothing here is trusted: the values
    are cut to a safe size, shown as a claim, and never acted on.
    """
    try:
        data = json.loads(body)["data"]
        charge_id, amount = data.get("charge_id"), data.get("amount_thb")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, None
    if isinstance(amount, bool) or not isinstance(amount, int) or not 0 <= amount <= 10**9:
        amount = None
    return (str(charge_id)[:40] if charge_id else None), amount


def handle_webhook(body: bytes, signature: Optional[str]) -> dict:
    """Process one "payment complete" notification. Opens its own transaction.

    Raises PaymentError: 401 for a bad or missing signature, 400 for a body that
    is not a payment event, 404 for an unknown charge, 409 when the gateway does
    not confirm the payment or the amounts differ. A notification that was
    already handled returns quietly.

    Each outcome is also written to the gateway's step log (`lib.gateway_log`),
    which is only for display.
    """
    shown = gateway_log.short_signature(signature)
    if not verify_signature(body, signature):
        claimed_id, claimed_thb = _claimed(body)
        gateway_log.record_alone(
            "signature_rejected", charge_id=claimed_id, amount_thb=claimed_thb, signature=shown, status_code=401
        )
        raise PaymentError(401, "Invalid webhook signature.")

    charge_id: Optional[str] = None
    try:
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
            result = _record_paid_charge(session, charge_id, claimed_amount, shown)
    except PaymentError as exc:
        # Whatever the transaction above wrote has been rolled back, so the
        # refusal is logged in a transaction of its own.
        gateway_log.record_alone(
            "notification_refused",
            charge_id=charge_id[:40] if charge_id else None,
            signature=shown,
            status_code=exc.status_code,
            reason=exc.message,
        )
        raise
    _tell_line_now()
    return result


def _tell_line_now() -> None:
    """Push "payment received" to the owner's LINE at once, not on the next scheduler pass.

    Runs after the transaction has committed. If LINE refuses, nothing is marked as
    sent and the scheduler retries, so the payment itself is never affected.
    """
    if not config.line_enabled():
        return
    try:
        from lib import line_bot

        line_bot.push_unsent(DEMO_WORKER_ID)
    except Exception:  # noqa: BLE001 - the income is recorded; the push is retried later
        logger.exception("Could not push the payment to LINE now; the scheduler will retry")


def _record_paid_charge(session: Session, charge_id: str, claimed_amount, shown_signature: str) -> dict:
    """Record the income for one paid charge, once. The signature is already verified."""
    # Confirm with the gateway instead of trusting the notification alone.
    # (With a real provider this is an API call, made before the transaction.)
    charge = gateway.confirm(session, charge_id)
    if charge is None:
        raise PaymentError(404, "The gateway does not know this charge.")
    if charge.status != "successful":
        raise PaymentError(409, "The gateway does not show this charge as paid.")
    if isinstance(claimed_amount, bool) or claimed_amount != charge.amount_thb:
        raise PaymentError(409, "The amount in the notification does not match the charge.")

    step = {"charge_id": charge.id, "amount_thb": charge.amount_thb, "worker_id": charge.worker_id}
    gateway_log.record(session, "signature_verified", signature=shown_signature, **step)

    already = (
        session.query(db.IncomeLine)
        .filter_by(worker_id=charge.worker_id, source_type="promptpay", line_ref=charge.id)
        .first()
    )
    if already is not None:
        gateway_log.record(session, "duplicate_ignored", line_id=already.id, **step)
        return {"ok": True, "duplicate": True, "line_id": already.id}

    line = capture.record_payment(
        session,
        charge.amount_thb,
        charge.payer_name,
        worker_id=charge.worker_id,
        reference=charge.id,
        account_id=charge.account_id,  # from the gateway's own record, not the notification
    )
    _mark_request(session, charge.id, "paid")
    gateway_log.record(session, "income_recorded", line_id=line.id, tier=line.tier, **step)
    logger.info("Recorded gateway payment %s as line %s at %s", charge.id, line.id, clock.now_iso(session))
    return {"ok": True, "line_id": line.id}
