"""Jinja2 set-up shared by every page: language, interface strings, icons, mock flag.

Pages are thin shells. All data comes from the JSON API (docs/API.md) and is drawn
by the scripts in app/static/js, so this module never imports backend internals.
"""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlencode

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from lib import config, i18n

STATIC_DIR = config.ROOT / "app" / "static"
templates = Jinja2Templates(directory=str(config.ROOT / "app" / "templates"))

# One icon family (24 px grid, 2 px round strokes) drawn for this project. The same
# paths are embedded in each page so the scripts use exactly the same set.
ICONS: dict[str, str] = {
    "chat": '<path d="M4 5h16v11H9l-5 4z"/><path d="M8 9h8M8 12h5"/>',
    "passport": '<rect x="5" y="3" width="14" height="18" rx="2"/><circle cx="12" cy="10" r="3"/><path d="M9 17h6"/>',
    "share": '<circle cx="6" cy="12" r="2.5"/><circle cx="17" cy="6" r="2.5"/><circle cx="17" cy="18" r="2.5"/><path d="M8.2 10.8l6.6-3.6M8.2 13.2l6.6 3.6"/>',
    "summary": '<path d="M4 20h16"/><path d="M7 16v-4M12 16V6M17 16V9"/>',
    "more": '<circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/>',
    "attach": '<path d="M20 11.5l-8 8a5 5 0 0 1-7-7l8.5-8.5a3.5 3.5 0 0 1 5 5L10 17.5a2 2 0 0 1-3-3l7.5-7.5"/>',
    "send": '<path d="M4 12l16-8-6 16-3-6z"/><path d="M11 14l9-10"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "x": '<path d="M6 6l12 12M18 6L6 18"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "mic": '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/>',
    "alert": '<path d="M12 4l9 16H3z"/><path d="M12 10v4.5M12 17.5v.01"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.5v.01"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    "file": '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 13h5M10 17h5"/>',
    "upload": '<path d="M12 16V5M7.5 9.5L12 5l4.5 4.5"/><path d="M5 16v3h14v-3"/>',
    "chevron": '<path d="M9 6l6 6-6 6"/>',
    "shield": '<path d="M12 3l8 3v6c0 4.5-3.2 7.8-8 9-4.8-1.2-8-4.5-8-9V6z"/><path d="M8.5 12l2.5 2.5 4.5-5"/>',
    "shield-x": '<path d="M12 3l8 3v6c0 4.5-3.2 7.8-8 9-4.8-1.2-8-4.5-8-9V6z"/><path d="M9.5 9.5l5 5M14.5 9.5l-5 5"/>',
    "copy": '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h8"/>',
    "link": '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    "bank": '<path d="M3 9l9-5 9 5z"/><path d="M5 10v7M9.5 10v7M14.5 10v7M19 10v7M3 20h18"/>',
    "coin": '<circle cx="12" cy="12" r="9"/><path d="M12 7v10M9 9.5h4.5a1.8 1.8 0 0 1 0 3.5H9M9 13h5a1.8 1.8 0 0 1 0 3.5H9"/>',
    "pause": '<path d="M8 5v14M16 5v14"/>',
    "play": '<path d="M7 5l12 7-12 7z"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="1.5"/>',
    "edit": '<path d="M4 20l1-4L16 5l3 3L8 19z"/><path d="M14 7l3 3"/>',
    "list": '<path d="M9 6h11M9 12h11M9 18h11M4.5 6v.01M4.5 12v.01M4.5 18v.01"/>',
    "bell": '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
    "settings": '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
    "calendar": '<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M4 10h16M8 3v4M16 3v4"/>',
    "lock": '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    "eye": '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.5"/>',
    "download": '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5"/><path d="M5 19h14"/>',
    "spark": '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 16v4M17 18h4"/>',
    "tap": '<path d="M9 11V5.5a1.5 1.5 0 0 1 3 0V11l5 1.2a2 2 0 0 1 1.5 2.3L17.5 20h-7L7 15.5a1.4 1.4 0 0 1 2-2z"/>',
}


def icon(name: str, cls: str = "") -> Markup:
    """Inline SVG for a named icon (decorative, hidden from screen readers)."""
    body = ICONS.get(name, ICONS["info"])
    classes = f"icon {cls}".strip()
    return Markup(
        f'<svg class="{classes}" viewBox="0 0 24 24" width="24" height="24" fill="none" '
        f'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        f'stroke-linejoin="round" aria-hidden="true" focusable="false">{body}</svg>'
    )


def _embed(value: Any) -> Markup:
    """JSON that is safe inside a <script type="application/json"> block."""
    text = json.dumps(value, ensure_ascii=False)
    return Markup(text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def _asset_version() -> str:
    """Newest modification time of our CSS and JS, so a browser never shows stale files."""
    newest = 0.0
    for folder in ("css", "js"):
        for path in (STATIC_DIR / folder).glob("*.*"):
            newest = max(newest, path.stat().st_mtime)
    return str(int(newest))


def current_lang(request: Request) -> str:
    """`?lang=` wins, then the `lang` cookie, then Thai."""
    asked = request.query_params.get("lang")
    if asked in i18n.LANGS:
        return asked
    return i18n.normalise(request.cookies.get("lang"))


def is_mock(request: Request) -> bool:
    """The sample-data layer is off unless the address carries `?mock=1`."""
    return request.query_params.get("mock") == "1"


def render(
    request: Request,
    template: str,
    *,
    page: str,
    title_key: str,
    tab: str = "",
    public: bool = False,
    status_code: int = 200,
    cfg: dict[str, Any] | None = None,
    **context: Any,
):
    lang = current_lang(request)
    mock = is_mock(request)
    version = _asset_version()

    # Query values that must survive navigation (the mock switch and its options).
    carried = {k: v for k, v in request.query_params.items() if k in ("mock", "empty")} if mock else {}

    def t(key: str, **values: Any) -> str:
        return i18n.t(key, lang, **values)

    def url(path: str) -> str:
        if not carried:
            return path
        joiner = "&" if "?" in path else "?"
        return f"{path}{joiner}{urlencode(carried)}"

    def asset(path: str) -> str:
        return f"/static/{path}?v={version}"

    other = "en" if lang == "th" else "th"

    def lang_url(code: str) -> str:
        return f"{request.url.path}?{urlencode({**carried, 'lang': code})}"

    page_cfg = {"lang": lang, "mock": mock, "page": page, "carried": carried}
    page_cfg.update(cfg or {})

    response = templates.TemplateResponse(
        request=request,
        name=template,
        status_code=status_code,
        context={
            "lang": lang,
            "other_lang": other,
            "mock": mock,
            "page": page,
            "tab": tab,
            "public": public,
            "title_key": title_key,
            "t": t,
            "url": url,
            "asset": asset,
            "lang_url": lang_url,
            "icon": icon,
            "config_json": _embed(page_cfg),
            "i18n_json": _embed(i18n.strings(lang)),
            "icons_json": _embed(ICONS),
            **context,
        },
    )
    if request.query_params.get("lang") in i18n.LANGS:
        response.set_cookie("lang", lang, max_age=60 * 60 * 24 * 365, samesite="lax")
    return response
