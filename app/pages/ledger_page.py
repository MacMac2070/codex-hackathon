"""The ledger page: money in and out, kept current, with exports for AI tools."""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.templating import render

router = APIRouter()


@router.get("/ledger")
def ledger(request: Request):
    return render(request, "ledger.html", page="ledger", tab="summary", title_key="nav_summary")
