"""Taking payments through the payment gateway.

Two halves that only meet at the webhook:

- Our app: `POST /api/payments/request` asks for a QR, and `POST /webhook/payment`
  receives the gateway's signed "payment complete" notification.
- The simulated gateway: `/api/gateway/...` is the pretend provider (look up a
  charge, draw its QR, let a customer pay). It is demo-only and returns 403 when
  ALLOW_DEV_ENDPOINTS is off. A real provider replaces this half entirely.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.dev import require_dev
from lib import db, gateway, payments
from lib.types import DEMO_WORKER_ID

router = APIRouter(tags=["payments"])


class RequestBody(BaseModel):
    amount_thb: int = Field(ge=1, le=gateway.MAX_CHARGE_THB)


class PayBody(BaseModel):
    payer_name: Optional[str] = Field(default=None, max_length=40)


# --- Our app ----------------------------------------------------------------


@router.post("/api/payments/request")
def request_payment(body: RequestBody):
    """Show a payment QR in the chat. The income is recorded when the customer pays."""
    try:
        with db.session_scope() as session:
            return payments.request_payment(session, body.amount_thb, DEMO_WORKER_ID)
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
