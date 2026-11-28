"""Passport signing, verification and tamper detection."""
import copy
import json

import pytest

from lib import config, db, signing
from lib.types import DEMO_WORKER_ID


@pytest.fixture()
def passport():
    return json.loads(config.FIXTURE_PASSPORT.read_text(encoding="utf-8"))


def test_canonical_form_ignores_key_order_and_unsigned_keys(passport):
    shuffled = dict(reversed(list(passport.items())))
    shuffled["generated_at"] = "2030-01-01T00:00:00Z"
    shuffled["lines"][0]["source"]["file_url"] = "/api/evidence/ev_x/file"
    assert signing.canonical_bytes(signing.signable(shuffled)) == signing.canonical_bytes(
        signing.signable(passport)
    )


def test_sign_and_verify_round_trip(session, passport):
    signed = signing.attach_integrity(session, DEMO_WORKER_ID, copy.deepcopy(passport))
    integrity = signed["integrity"]
    assert integrity["passport_id"].startswith("pp_")
    assert integrity["verify_url"].endswith("/verify/" + integrity["passport_id"])
    assert signing.verify_payload(signed, integrity["signature"], integrity["public_key"])

    result = signing.verify_snapshot(session, integrity["passport_id"])
    assert result["valid"] is True
    assert result["checks"] == {"hash_matches": True, "signature_valid": True}
    assert result["sha256_signed"] == result["sha256_recomputed"] == integrity["sha256"]
    assert result["payload"]["summary"]["avg_monthly_income_thb"] == 18000


def test_any_changed_number_fails_verification(session, passport):
    signed = signing.attach_integrity(session, DEMO_WORKER_ID, copy.deepcopy(passport))
    integrity = signed["integrity"]
    edited = copy.deepcopy(signed)
    edited["summary"]["avg_monthly_income_thb"] = 25000
    assert not signing.verify_payload(edited, integrity["signature"], integrity["public_key"])
    edited = copy.deepcopy(signed)
    edited["lines"][0]["amount_thb"] += 1
    assert not signing.verify_payload(edited, integrity["signature"], integrity["public_key"])


def test_a_different_key_does_not_verify(session, passport):
    signed = signing.attach_integrity(session, DEMO_WORKER_ID, copy.deepcopy(passport))
    other = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="  # 32 zero bytes
    assert not signing.verify_payload(signed, signed["integrity"]["signature"], other)
    assert not signing.verify_payload(signed, "not-base64!", signed["integrity"]["public_key"])


def test_unchanged_passport_reuses_its_snapshot(session, passport):
    first = signing.attach_integrity(session, DEMO_WORKER_ID, copy.deepcopy(passport))
    second = signing.attach_integrity(session, DEMO_WORKER_ID, copy.deepcopy(passport))
    assert first["integrity"]["passport_id"] == second["integrity"]["passport_id"]
    changed = copy.deepcopy(passport)
    changed["summary"]["counted_total_thb"] += 100
    third = signing.attach_integrity(session, DEMO_WORKER_ID, changed)
    assert third["integrity"]["passport_id"] != first["integrity"]["passport_id"]
    assert session.query(db.PassportSnapshot).count() == 2


def test_tamper_demo_fails_then_restores(session, passport):
    signed = signing.attach_integrity(session, DEMO_WORKER_ID, copy.deepcopy(passport))
    pid = signed["integrity"]["passport_id"]

    change = signing.tamper(session, pid)
    assert change == {"ok": True, "field": "avg_monthly_income_thb", "old": 18000, "new": 25000}
    result = signing.verify_snapshot(session, pid)
    assert result["valid"] is False
    assert result["checks"] == {"hash_matches": False, "signature_valid": False}
    assert result["tampered_demo"] is True
    assert result["payload"]["summary"]["avg_monthly_income_thb"] == 25000

    # Tampering twice still restores to the true original.
    signing.tamper(session, pid, field="verified_share")
    assert signing.restore(session, pid) == {"ok": True}
    result = signing.verify_snapshot(session, pid)
    assert result["valid"] is True
    assert result["tampered_demo"] is False


def test_tamper_rejects_bad_fields_and_unknown_ids(session, passport):
    signed = signing.attach_integrity(session, DEMO_WORKER_ID, copy.deepcopy(passport))
    pid = signed["integrity"]["passport_id"]
    with pytest.raises(ValueError):
        signing.tamper(session, pid, field="summary_text")
    with pytest.raises(ValueError):
        signing.tamper(session, pid, field="nope")
    assert signing.tamper(session, "pp_missing") is None
    assert signing.verify_snapshot(session, "pp_missing") is None
    assert signing.restore(session, "pp_missing") is None


def test_key_is_created_once_with_private_permissions(session, passport, temp_app):
    signing.attach_integrity(session, DEMO_WORKER_ID, copy.deepcopy(passport))
    key_file = temp_app / "keys" / "passport_ed25519.pem"
    assert key_file.exists()
    assert oct(key_file.stat().st_mode & 0o777) == "0o600"
    first = signing.public_key_b64()
    signing._key_cache.clear()
    assert signing.public_key_b64() == first  # reloaded from disk, not regenerated
