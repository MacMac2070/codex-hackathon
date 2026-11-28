"""LINE bot webhook. `POST /api/line/webhook`, with `POST /webhook/line` as an alias.

Answers 503 when no LINE channel is configured and 400 on a bad signature. The
signature is always checked against the raw request body.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request

from lib import line_bot, pipeline

router = APIRouter(tags=["line"])


@router.post("/api/line/webhook")
@router.post("/webhook/line")
async def line_webhook(
    request: Request,
    background: BackgroundTasks,
    x_line_signature: Optional[str] = Header(default=None),
):
    body = await request.body()
    try:
        evidence_ids = line_bot.handle_webhook(body, x_line_signature)
    except line_bot.LineError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    for evidence_id in evidence_ids:
        background.add_task(pipeline.process_evidence, evidence_id)
    return {"ok": True}
