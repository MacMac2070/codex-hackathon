"""Calm HTML error pages. `app.main` calls `render(request, status_code, message)`."""
from __future__ import annotations

import logging

from fastapi import Request

from app import templating

logger = logging.getLogger("tangtua.pages")


def render(request: Request, status_code: int, message: str):
    # The raw message goes to the log only: the page shows a short human sentence.
    logger.info("HTML error %s on %s: %s", status_code, request.url.path, message)
    if status_code == 404:
        kind = "not_found"
    elif status_code == 410:
        kind = "gone"
    else:
        kind = "generic"
    return templating.render(
        request,
        "error.html",
        page="error",
        title_key=f"error_{kind}_title",
        status_code=status_code,
        kind=kind,
    )
