"""Shared pytest fixtures: every test gets its own temporary database and uploads folder."""
from __future__ import annotations

import os

os.environ.setdefault("ENABLE_SCHEDULER", "0")
os.environ.setdefault("ALLOW_DEV_ENDPOINTS", "1")

import pytest  # noqa: E402

from lib import config, db  # noqa: E402


@pytest.fixture(autouse=True)
def _polish_switch(monkeypatch):
    """Model polishing is opt-in in the app. Tests that mock a model need it on;
    with no key set (the default in tests) it changes nothing."""
    monkeypatch.setattr(config, "LLM_POLISH_TEXT", True)


@pytest.fixture()
def temp_app(tmp_path, monkeypatch):
    """Point the app at a throwaway instance folder with no keys set."""
    monkeypatch.setattr(config, "INSTANCE_DIR", tmp_path)
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(config, "KEY_DIR", tmp_path / "keys")
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(config, "LINE_CHANNEL_SECRET", "")
    monkeypatch.setattr(config, "LINE_CHANNEL_ACCESS_TOKEN", "")
    monkeypatch.setattr(config, "USE_FIXTURE", False)
    monkeypatch.setattr(config, "ENABLE_SCHEDULER", False)
    db.configure(f"sqlite:///{tmp_path / 'test.db'}")
    db.init_db()
    yield tmp_path
    db.configure(f"sqlite:///{tmp_path / 'closed.db'}")


@pytest.fixture()
def session(temp_app):
    with db.session_scope() as s:
        yield s


@pytest.fixture()
def client(temp_app):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
