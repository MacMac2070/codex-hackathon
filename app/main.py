"""TangTua AI: FastAPI entry point.

Run with:  uvicorn app.main:app --reload

Every module in `app/api` and `app/pages` that defines a module-level `router`
is mounted automatically, so adding a feature never means editing this file.
"""
from __future__ import annotations

import importlib
import logging
import pkgutil
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

import app.api as api_pkg
import app.pages as pages_pkg
from lib import config, db

logger = logging.getLogger("tangtua")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Nothing to set up by hand: tables, demo worker and signing keys appear here.
    db.init_db()
    scheduler = None
    if config.ENABLE_SCHEDULER:
        try:
            from lib import scheduler as scheduler_mod  # optional, added later

            scheduler = scheduler_mod.start()
        except ModuleNotFoundError:
            scheduler = None
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)


app = FastAPI(
    title="TangTua AI",
    description="Prototype, synthetic data, not a credit decision.",
    lifespan=lifespan,
)

app.mount(
    "/static",
    StaticFiles(directory=str(config.ROOT / "app" / "static")),
    name="static",
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    # Share tokens live in the page address, so never pass the address on to other sites.
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


def _wants_json(request: Request) -> bool:
    return request.url.path.startswith("/api/") or request.url.path.startswith("/webhook/")


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    """API errors always return {"error": "message"} (shared contract)."""
    if _wants_json(request):
        return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)
    try:
        from app.pages import errors as error_pages  # optional friendly HTML page

        return error_pages.render(request, exc.status_code, str(exc.detail))
    except Exception:  # noqa: BLE001 - fall back to JSON if the page is unavailable
        return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, exc: RequestValidationError):
    first = exc.errors()[0] if exc.errors() else {}
    where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
    message = first.get("msg", "Invalid request")
    return JSONResponse(
        {"error": f"{where}: {message}" if where else message}, status_code=422
    )


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s", request.url.path)
    return JSONResponse({"error": "Something went wrong on our side."}, status_code=500)


def _mount_routers(package) -> None:
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda m: m.name):
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        router = getattr(module, "router", None)
        if router is not None:
            app.include_router(router)


_mount_routers(api_pkg)
_mount_routers(pages_pkg)


@app.get("/healthz")
def healthz():
    return {"ok": True}
