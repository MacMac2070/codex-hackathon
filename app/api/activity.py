"""Activity log: everything the app did by itself, in plain words."""
from __future__ import annotations

from fastapi import APIRouter

from lib import db
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["activity"])

MAX_ITEMS = 200


@router.get("/activity")
def activity():
    with db.session_scope() as session:
        rows = (
            session.query(db.ActivityLog)
            .filter_by(worker_id=DEMO_WORKER_ID)
            .order_by(db.ActivityLog.id.desc())
            .limit(MAX_ITEMS)
            .all()
        )
        return {
            "items": [
                {
                    "id": row.id,
                    "kind": row.kind,
                    "text": {"th": row.detail.get("th", ""), "en": row.detail.get("en", "")},
                    "created_at": row.created_at,
                }
                for row in rows
            ]
        }
