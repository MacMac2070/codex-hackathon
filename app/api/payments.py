"""Taking payments through the payment gateway.

Two halves that only meet at the webhook:

- Our app: `POST /api/payments/request` asks for a QR, and `POST /webhook/payment`
  receives the gateway's signed "payment complete" notification.
- The simulated gateway: `/api/gateway/...` is the pretend provider (look up a
  charge, draw its QR, let a customer pay, the stall's standing QR, and the step
  log shown at /gateway). It is demo-only and returns 403 when
  ALLOW_DEV_ENDPOINTS is off. A real provider replaces this half entirely.
- Stage controls: `/api/gateway/demo/...` sends a notification again, sends a
  forged one, and plays a busy lunch. Demo-only in the same way.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.dev import require_dev
from lib import accounts, db, gateway, gateway_log, payments
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("ruam.api.payments")

router = APIRouter(tags=["payments"])

# "Busy lunch": five customers pay the stall's QR one after another.
BUSY_LUNCH = (
    (45, "Khun Ploy"),
    (60, "Khun Nat"),
    (120, "Khun Somsak"),
    (80, "Khun Mai"),
    (150, "Khun Arthit"),
)
BUSY_LUNCH_GAP_SECONDS = 2.0
_busy_lock = threading.Lock()
_busy_thread: Optional[threading.Thread] = None


class RequestBody(BaseModel):
    amount_thb: int = Field(ge=1, le=gateway.MAX_CHARGE_THB)
    account_id: Optional[str] = Field(default=None, max_length=64)  # default account when left out


class PayBody(BaseModel):
    payer_name: Optional[str] = Field(default=None, max_length=40)


class StallPayBody(RequestBody):
    """An amount keyed in by the customer: the same limits as any other charge."""

    payer_name: Optional[str] = Field(default=None, max_length=40)


class ReplayBody(BaseModel):
    charge_id: Optional[str] = Field(default=None, max_length=64)


# --- Our app ----------------------------------------------------------------


@router.post("/api/payments/request")
def request_payment(body: RequestBody):
    """Show a payment QR in the chat. The income is recorded when the customer pays."""
    try:
        with db.session_scope() as session:
            return payments.request_payment(session, body.amount_thb, DEMO_WORKER_ID, body.account_id)
    except payments.PaymentError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


@router.post("/webhook/payment")
async def payment_webhook(
    request: Request,
    x_gateway_signature: Optional[str] = Header(default=None),
):
    """The gateway's notification. The signature is checked against the raw body."""
    body = await request.body()
    try:
        return payments.handle_webhook(body, x_gateway_signature)
    except payments.PaymentError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


# --- The simulated gateway --------------------------------------------------


@router.get("/api/gateway/charges/{charge_id}")
def get_charge(charge_id: str):
    require_dev()
    try:
        with db.session_scope() as session:
            return gateway.charge_to_dict(session, gateway.get_charge(session, charge_id))
    except gateway.GatewayError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


@router.get("/api/gateway/charges/{charge_id}/qr.svg")
def charge_qr(charge_id: str):
    require_dev()
    try:
        with db.session_scope() as session:
            gateway.get_charge(session, charge_id)
    except gateway.GatewayError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    return Response(
        content=gateway.qr_svg(charge_id),
        media_type="image/svg+xml",
        headers={"Cache-Control": "private, max-age=600"},
    )


@router.post("/api/gateway/charges/{charge_id}/pay")
def pay_charge(charge_id: str, body: Optional[PayBody] = None):
    """The customer pays (simulated). The gateway then notifies our webhook."""
    require_dev()
    try:
        # The payment is committed first; the notification is sent with no
        # transaction open, as a separate system would.
        with db.session_scope() as session:
            event = gateway.pay(session, charge_id, body.payer_name if body else None)
    except gateway.GatewayError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    try:
        gateway.deliver(event)
    except payments.PaymentError as exc:
        raise HTTPException(502, f"The payment went through, but the shop's system refused the notification: {exc.message}") from exc
    except Exception as exc:  # noqa: BLE001 - report it; paying again resends the notification
        raise HTTPException(502, "The payment went through, but the shop's system could not be told. Tap pay again to resend the notification.") from exc
    return {"status": "successful", "charge_id": charge_id}


# --- The stall's standing QR (simulated) ------------------------------------


def _stall_charge(amount_thb: int, payer_name: Optional[str] = None, account_id: Optional[str] = None) -> dict:
    """A customer pays the standing QR: the charge is opened, paid and committed.

    Returns the event to send. The notification goes out afterwards, with no
    transaction open, as it would from a separate system.
    """
    with db.session_scope() as session:
        return gateway.pay_stall(session, amount_thb, payer_name, DEMO_WORKER_ID, account_id)


@router.get("/api/gateway/stall")
def get_stall():
    """What the customer's screen needs after scanning the standing QR."""
    require_dev()
    with db.session_scope() as session:
        return gateway.stall_to_dict(session, DEMO_WORKER_ID)


@router.get("/api/gateway/stall/qr.svg")
def stall_qr(account: Optional[str] = None):
    """The standee QR; `?account=<id>` gives the QR for one of the owner's accounts."""
    require_dev()
    if account:
        with db.session_scope() as session:
            if account not in {a.id for a in accounts.on_qr(session, DEMO_WORKER_ID)}:
                raise HTTPException(404, "This account is not shown on the stall's QR.")
    return Response(
        content=gateway.stall_qr_svg(account),
        media_type="image/svg+xml",
        headers={"Cache-Control": "private, max-age=600"},
    )


@router.post("/api/gateway/stall/pay")
def pay_stall(body: StallPayBody):
    """A customer pays the standing QR (simulated). The gateway then notifies our
    webhook, which records the income. The owner does nothing."""
    require_dev()
    try:
        event = _stall_charge(body.amount_thb, body.payer_name, body.account_id)
    except gateway.GatewayError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    try:
        result = gateway.deliver(event)
    except payments.PaymentError as exc:
        raise HTTPException(502, f"The payment went through, but the shop's system refused the notification: {exc.message}") from exc
    except Exception as exc:  # noqa: BLE001 - report it; the gateway page can send the notification again
        logger.exception("A stall payment could not be delivered to the webhook")
        raise HTTPException(502, "The payment went through, but the shop's system could not be told. The notification can be sent again from the gateway page.") from exc
    return {
        "status": "successful",
        "charge_id": event["data"]["charge_id"],
        "amount_thb": event["data"]["amount_thb"],
        "line_id": result.get("line_id"),
    }


# --- The step log and the stage controls (simulated) ------------------------


@router.get("/api/gateway/events")
def gateway_events(
    after: Optional[int] = Query(default=None, ge=0),
    limit: int = Query(default=gateway_log.DEFAULT_LIMIT, ge=1, le=gateway_log.MAX_LIMIT),
):
    """Each step of each payment, oldest first. `after` returns only later steps;
    without it the most recent steps are returned."""
    require_dev()
    with db.session_scope() as session:
        return gateway_log.feed(session, after, limit, DEMO_WORKER_ID)


@router.post("/api/gateway/demo/replay")
def replay_webhook(body: Optional[ReplayBody] = None):
    """Send a notification that was already sent, again. It is signed correctly,
    so it is accepted, and then ignored as a duplicate: nothing new is recorded."""
    require_dev()
    asked = body.charge_id if body else None
    with db.session_scope() as session:
        charge = gateway.confirm(session, asked) if asked else gateway.latest_paid(session, DEMO_WORKER_ID)
        if charge is None or charge.status != "successful":
            raise HTTPException(409, "No payment has been made yet. Make one first, then send its notification again.")
        event = gateway.build_event(charge)
    try:
        result = gateway.deliver(event, resend=True)
    except payments.PaymentError as exc:
        raise HTTPException(502, f"The shop's system refused the notification: {exc.message}") from exc
    except Exception as exc:  # noqa: BLE001 - report it; the button can be pressed again
        logger.exception("A repeated notification could not be delivered to the webhook")
        raise HTTPException(502, "The shop's system could not be reached.") from exc
    return {
        "charge_id": event["data"]["charge_id"],
        "amount_thb": event["data"]["amount_thb"],
        "duplicate": bool(result.get("duplicate")),
        "line_id": result.get("line_id"),
    }


@router.post("/api/gateway/demo/forge")
def forge_webhook():
    """Send a notification the gateway never issued, signed with the wrong key.
    The webhook answers 401 and nothing is recorded."""
    require_dev()
    try:
        result = gateway.send_forged()
    except Exception as exc:  # noqa: BLE001 - only a failure to reach the webhook arrives here
        logger.exception("The forged notification could not be sent to the webhook")
        raise HTTPException(502, "The shop's system could not be reached.") from exc
    with db.session_scope() as session:
        recorded = session.query(db.IncomeLine).filter_by(line_ref=result["charge_id"]).first() is not None
    return {**result, "recorded": recorded}


def _run_busy_lunch() -> None:
    """Pay the stall's QR five times, a couple of seconds apart (background thread)."""
    try:
        for index, (amount_thb, payer_name) in enumerate(BUSY_LUNCH):
            if index:
                time.sleep(BUSY_LUNCH_GAP_SECONDS)
            try:
                gateway.deliver(_stall_charge(amount_thb, payer_name))
            except gateway.GatewayError as exc:
                # The stall stopped taking payments part-way (a demo reset, say).
                logger.warning("Busy lunch stopped at payment %s of %s: %s", index + 1, len(BUSY_LUNCH), exc.message)
                return
            except Exception:  # noqa: BLE001 - one lost payment must not stop the others; it is reported
                logger.exception("Busy lunch payment %s of %s did not complete", index + 1, len(BUSY_LUNCH))
    finally:
        _busy_lock.release()


@router.post("/api/gateway/demo/busy-lunch")
def busy_lunch():
    """Five customers pay the stall's QR about two seconds apart. Returns at once;
    the payments arrive in the step log and in the owner's chat by themselves."""
    global _busy_thread
    require_dev()
    with db.session_scope() as session:
        if not gateway.stall_to_dict(session, DEMO_WORKER_ID)["accepting"]:
            raise HTTPException(409, "This stall is not taking QR payments yet.")
    if not _busy_lock.acquire(blocking=False):
        raise HTTPException(409, "A busy lunch is already under way. Wait for it to finish.")
    try:
        thread = threading.Thread(target=_run_busy_lunch, name="busy-lunch", daemon=True)
        thread.start()
    except BaseException:
        _busy_lock.release()
        raise
    _busy_thread = thread
    amounts = [amount_thb for amount_thb, _payer in BUSY_LUNCH]
    return {
        "ok": True,
        "count": len(amounts),
        "gap_seconds": BUSY_LUNCH_GAP_SECONDS,
        "amounts_thb": amounts,
        "total_thb": sum(amounts),
    }
