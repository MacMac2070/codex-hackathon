"""Share links: tokens, expiry on the demo clock, revoking, access logs."""
from __future__ import annotations

import hashlib

import pytest

from lib import clock, db, share


@pytest.fixture()
def clean_view_listeners(monkeypatch):
    monkeypatch.setattr(share, "view_listeners", [])
    return share.view_listeners


def test_create_stores_only_the_hash_and_a_hint(session):
    grant, token = share.create_grant(session, "  Krungsri branch  ", 30)

    assert len(token) >= 43  # 32 random bytes, url-safe
    assert grant.recipient_name == "Krungsri branch"
    assert grant.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert grant.token_hint == token[-4:]
    assert grant.revoked_at is None
    assert grant.created_at.endswith("Z") and grant.expires_at.endswith("Z")
    lifetime = clock.parse_iso(grant.expires_at) - clock.parse_iso(grant.created_at)
    assert lifetime.days == 30

    # The raw token is nowhere in the stored row.
    stored = session.get(db.ShareGrant, grant.id)
    for column in db.ShareGrant.__table__.columns:
        assert token not in str(getattr(stored, column.name))


def test_tokens_are_different_every_time(session):
    tokens = {share.create_grant(session, "Lender")[1] for _ in range(5)}
    assert len(tokens) == 5


def test_default_lifetime_is_thirty_days(session):
    grant, _ = share.create_grant(session, "Lender")
    lifetime = clock.parse_iso(grant.expires_at) - clock.parse_iso(grant.created_at)
    assert lifetime.days == 30


@pytest.mark.parametrize(
    "name, days",
    [("", 30), ("   ", 30), ("x" * 81, 30), (None, 30), ("Lender", 0), ("Lender", 366), ("Lender", 1.5), ("Lender", "30"), ("Lender", True)],
)
def test_create_rejects_bad_input(session, name, days):
    with pytest.raises(share.ShareError):
        share.create_grant(session, name, days)
    assert session.query(db.ShareGrant).count() == 0


def test_limits_are_inclusive(session):
    share.create_grant(session, "x", 1)
    share.create_grant(session, "x" * 80, 365)


def test_resolve_and_view_logs_an_access(session, clean_view_listeners):
    grant, token = share.create_grant(session, "Lender", 7)
    heard = []
    clean_view_listeners.append(lambda s, g: heard.append(g.id))

    assert share.resolve(session, token).id == grant.id
    share.record_view(session, grant)
    share.record_view(session, grant)

    assert heard == [grant.id, grant.id]
    listed = share.list_grants(session)
    assert len(listed) == 1
    assert listed[0]["id"] == grant.id
    assert listed[0]["status"] == "active"
    assert listed[0]["token_hint"] == token[-4:]
    assert listed[0]["recipient_name"] == "Lender"
    assert len(listed[0]["access_log"]) == 2
    assert all(view["viewed_at"].endswith("Z") for view in listed[0]["access_log"])
    assert set(listed[0]) == {
        "id", "token_hint", "recipient_name", "created_at", "expires_at", "revoked_at",
        "status", "access_log",
    }
    assert "token" not in listed[0] and "token_hash" not in listed[0]


def test_unknown_token_is_not_found(session):
    share.create_grant(session, "Lender")
    with pytest.raises(share.ShareNotFound):
        share.resolve(session, "not-a-real-token")
    with pytest.raises(share.ShareNotFound):
        share.resolve(session, "")


def test_the_id_or_the_hash_cannot_be_used_as_a_token(session):
    grant, _ = share.create_grant(session, "Lender")
    for not_a_token in (grant.id, grant.token_hash, grant.token_hint):
        with pytest.raises(share.ShareNotFound):
            share.resolve(session, not_a_token)


def test_revoked_link_is_gone(session):
    grant, token = share.create_grant(session, "Lender")
    revoked = share.revoke(session, token)
    assert revoked.id == grant.id
    assert revoked.revoked_at.endswith("Z")
    with pytest.raises(share.ShareGone):
        share.resolve(session, token)
    assert share.list_grants(session)[0]["status"] == "revoked"


def test_revoke_by_id_and_revoking_twice_keeps_the_first_time(session):
    grant, token = share.create_grant(session, "Lender")
    first = share.revoke(session, grant.id).revoked_at
    clock.advance(session, days=2)
    assert share.revoke(session, token).revoked_at == first
    with pytest.raises(share.ShareNotFound):
        share.revoke(session, "sg_missing")


def test_expired_link_is_gone_on_the_demo_clock(session):
    grant, token = share.create_grant(session, "Lender", 7)

    clock.advance(session, days=6)
    assert share.resolve(session, token).id == grant.id
    assert share.list_grants(session)[0]["status"] == "active"

    clock.advance(session, days=2)
    with pytest.raises(share.ShareGone):
        share.resolve(session, token)
    assert share.list_grants(session)[0]["status"] == "expired"


def test_extend_adds_days_and_revives_an_expired_link(session):
    grant, token = share.create_grant(session, "Lender", 7)
    before = clock.parse_iso(grant.expires_at)
    share.extend(session, grant.id, 10)
    assert (clock.parse_iso(grant.expires_at) - before).days == 10

    clock.advance(session, days=60)  # long expired
    with pytest.raises(share.ShareGone):
        share.resolve(session, token)
    share.extend(session, grant.id, 5)  # counted from now, not from the old expiry
    assert share.resolve(session, token).id == grant.id
    remaining = clock.parse_iso(grant.expires_at) - clock.now(session)
    assert 4 <= remaining.days <= 5


def test_extend_rejects_bad_input_and_revoked_links(session):
    grant, _ = share.create_grant(session, "Lender")
    for bad in (0, 366, "7", None):
        with pytest.raises(share.ShareError):
            share.extend(session, grant.id, bad)
    with pytest.raises(share.ShareNotFound):
        share.extend(session, "sg_missing", 7)
    share.revoke(session, grant.id)
    with pytest.raises(share.ShareGone):
        share.extend(session, grant.id, 7)


def test_failing_view_listener_is_logged_not_raised(session, clean_view_listeners):
    grant, _ = share.create_grant(session, "Lender")
    heard = []

    def broken(s, g):
        s.add(db.ActivityLog(worker_id=g.worker_id, kind="half", detail={}, created_at="x"))
        s.flush()
        raise RuntimeError("listener exploded")

    clean_view_listeners.extend([broken, lambda s, g: heard.append(g.id)])
    view = share.record_view(session, grant)

    assert view.share_grant_id == grant.id
    assert heard == [grant.id]  # later listeners still run
    assert session.query(db.ShareView).count() == 1  # the view itself is kept
    assert session.query(db.ActivityLog).count() == 0  # the broken listener's write is not


def test_list_is_newest_first_and_per_worker(session):
    share.create_grant(session, "First")
    clock.advance(session, hours=1)
    share.create_grant(session, "Second")
    assert [g["recipient_name"] for g in share.list_grants(session)] == ["Second", "First"]
    assert share.list_grants(session, "someone-else") == []
