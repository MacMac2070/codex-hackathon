"""POST /api/evidence and GET /api/evidence.

Checkpoint 1 version: a stub so the frontend can build the upload flow.
The backend workstream replaces this with the real pipeline.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import JSONResponse

from lib import db

router = APIRouter(prefix="/api", tags=["evidence"])


@router.post("/evidence", status_code=202)
async def upload_evidence(
    file: UploadFile = File(...),
    source_type: Optional[str] = Form(None),
):
    await file.read()
    return JSONResponse(
        {"evidence_id": db.new_id("ev"), "status": "processing"}, status_code=202
    )


@router.get("/evidence")
def list_evidence():
    return {"items": []}
