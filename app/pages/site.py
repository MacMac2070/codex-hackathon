"""HTML pages (docs/API.md section 7).

Each page is a shell: the template lays out the screen and the script in
app/static/js draws the data from the JSON API, polling so nothing needs a
refresh button.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from app.templating import render

router = APIRouter(include_in_schema=False)


def _with_query(request: Request, path: str) -> str:
    query = request.url.query
    return f"{path}?{query}" if query else path


@router.get("/")
def home(request: Request):
    return RedirectResponse(_with_query(request, "/chat"), status_code=307)


@router.get("/chat")
def chat(request: Request):
    return render(request, "chat.html", page="chat", tab="chat", title_key="nav_chat")


@router.get("/line")
def line_chat(request: Request):
    """The same conversation as /chat, dressed as the LINE chat it stands in for."""
    return render(request, "line.html", page="line", title_key="line_title")


@router.get("/upload")
def upload(request: Request):
    return render(request, "upload.html", page="upload", tab="more", title_key="upload_title")


@router.get("/passport")
def passport(request: Request):
    return render(request, "passport.html", page="passport", tab="passport", title_key="passport_title")


@router.get("/review")
def review(request: Request):
    return render(request, "review.html", page="review", tab="more", title_key="review_title")


@router.get("/consent")
def consent(request: Request):
    return render(request, "consent.html", page="consent", tab="more", title_key="consent_title")


@router.get("/share/{token}")
@router.get("/lender/{token}")
def lender(request: Request, token: str):
    return render(
        request,
        "lender.html",
        page="lender",
        public=True,
        title_key="lender_title",
        cfg={"token": token},
    )


@router.get("/verify/{passport_id}")
def verify(request: Request, passport_id: str):
    return render(
        request,
        "verify.html",
        page="verify",
        public=True,
        title_key="verify_title",
        cfg={"passport_id": passport_id},
    )


@router.get("/messages")
def messages(request: Request):
    return render(request, "messages.html", page="messages", tab="more", title_key="messages_title")


@router.get("/accounts")
def accounts_page(request: Request):
    return render(request, "accounts.html", page="accounts", tab="more", title_key="accounts_title")


@router.get("/memory")
def memory_page(request: Request):
    return render(request, "memory.html", page="memory", tab="more", title_key="memory_title")


@router.get("/activity")
def activity(request: Request):
    return render(request, "activity.html", page="activity", tab="more", title_key="activity_title")


@router.get("/more")
def more(request: Request):
    return render(request, "more.html", page="more", tab="more", title_key="nav_more")


@router.get("/admin")
def admin(request: Request):
    return render(request, "admin.html", page="admin", tab="more", title_key="admin_title")


@router.get("/admin/seed")
def admin_seed(request: Request):
    """Loads the demo data (POST /api/dev/seed from the page) and then opens the chat."""
    return render(
        request,
        "admin.html",
        page="admin",
        tab="more",
        title_key="admin_title",
        cfg={"autoseed": True},
    )
