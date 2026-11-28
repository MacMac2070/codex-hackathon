"""Demo-only controls. `POST /api/dev/reset` clears the demo worker's data.

Returns 403 unless `ALLOW_DEV_ENDPOINTS` is on.
"""
from __future__ import annotations

import logging
import shutil

from fastapi import APIRouter, HTTPException

from lib import config, db
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.api.dev")

router = APIRouter(prefix="/api/dev", tags=["dev"])


def require_dev() -> None:
    if not config.ALLOW_DEV_ENDPOINTS:
        raise HTTPException(403, "Demo controls are switched off on this server.")


def empty_uploads() -> list[str]:
    """Delete everything in the uploads folder. Returns the names that could not be removed."""
    folder = config.UPLOAD_DIR
    folder.mkdir(parents=True, exist_ok=True)
    failed = []
    for child in folder.iterdir():
        try:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        except OSError:
            logger.exception("Could not remove %s from the uploads folder", child.name)
            failed.append(child.name)
    return failed


@router.post("/reset")
def reset():
    require_dev()
    with db.session_scope() as session:
        db.reset_worker(session, DEMO_WORKER_ID)
    failed = empty_uploads()
    if failed:
        raise HTTPException(
            500,
            f"The data was cleared, but {len(failed)} uploaded file(s) could not be removed.",
        )
    return {"ok": True}
