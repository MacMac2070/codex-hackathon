"""Pages of the simulated payment gateway.

`/pay/{charge_id}` and `/stall` stand in for the customer's banking app. The
first shows who is asking for how much and has one button to pay; the second is
what opens when a customer scans the stall's standing QR, where they key in the
amount themselves. Both are public (the customer is not the owner), move no
money and are labelled "simulated".

`/gateway` is the demo stage: the customer's phone, the gateway's step log and
the owner's phone side by side, for showing on a big screen.
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.templating import render

router = APIRouter()


@router.get("/pay/{charge_id}")
def pay(request: Request, charge_id: str):
    return render(
        request,
        "pay.html",
        page="pay",
        public=True,
        title_key="pay_title",
        cfg={"charge_id": charge_id},
    )


@router.get("/stall")
def stall(request: Request):
    return render(request, "stall.html", page="stall", public=True, title_key="stall_title")


@router.get("/gateway")
def gateway_stage(request: Request):
    return render(request, "gateway.html", page="gateway", tab="more", title_key="gw_title")
