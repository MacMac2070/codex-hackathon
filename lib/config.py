"""Runtime settings. Everything has a default so the app runs with zero keys.

Read values as `config.NAME` at call time (not `from lib.config import NAME`) so
tests can point the app at a temporary folder.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


# Storage (local SQLite file and an uploads folder; both git-ignored).
INSTANCE_DIR = Path(os.getenv("INSTANCE_DIR", str(ROOT / "instance")))
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{INSTANCE_DIR / 'tangtua.db'}")
UPLOAD_DIR = Path(os.getenv("STORAGE_BUCKET", str(INSTANCE_DIR / "uploads")))
KEY_DIR = INSTANCE_DIR / "keys"

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8000").rstrip("/")

# Optional OpenAI model. With a key, the model drives the chat (lib/agent.py) and
# reads uploaded images. With no key the app uses its built-in rules and fixtures.
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-6-luna")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")

# Let the model smooth the wording of the summary and nudges (off by default:
# the fixed templates are instant and the same every time).
LLM_POLISH_TEXT = _flag("LLM_POLISH_TEXT", "0")

# Optional real LINE bot. Without these the /chat simulator is the front door.
LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "")
LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")

# Payment gateway webhook. The shared secret signs each notification; if unset,
# one is created on first use in instance/keys. GATEWAY_WEBHOOK_URL makes the
# simulated gateway deliver over real HTTP instead of calling the handler directly.
GATEWAY_WEBHOOK_SECRET = os.getenv("GATEWAY_WEBHOOK_SECRET", "")
GATEWAY_WEBHOOK_URL = os.getenv("GATEWAY_WEBHOOK_URL", "")

# Serve fixtures/passport.json from GET /api/passport instead of real data.
USE_FIXTURE = _flag("USE_FIXTURE", "0")
# Demo-only endpoints under /api/dev (reset, seed, advance-time, tamper).
ALLOW_DEV_ENDPOINTS = _flag("ALLOW_DEV_ENDPOINTS", "1")
# Start APScheduler jobs (off in tests).
ENABLE_SCHEDULER = _flag("ENABLE_SCHEDULER", "1")

TIMEZONE = "Asia/Bangkok"

SYNTHETIC_DIR = ROOT / "data" / "synthetic"
EXPECTED_DIR = SYNTHETIC_DIR / "expected"
FIXTURE_PASSPORT = ROOT / "fixtures" / "passport.json"
PROMPTS_DIR = ROOT / "prompts"
# The one file that holds all of the demo's mock data (see lib/mockdata.py).
MOCK_DATA = ROOT / "mock_data.json"


def llm_enabled() -> bool:
    return bool(LLM_API_KEY)


def line_enabled() -> bool:
    return bool(LINE_CHANNEL_SECRET and LINE_CHANNEL_ACCESS_TOKEN)
