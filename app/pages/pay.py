"""The customer's payment screen for the simulated payment gateway.

This stands in for the customer's banking app: it shows who is asking for how
much and has one button to pay. It is public (the customer is not the owner),
moves no money and is labelled "simulated".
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
