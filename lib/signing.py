"""Ed25519 signing of the Financial Passport.

The Passport is turned into canonical JSON (RFC 8785, the JSON Canonicalization
Scheme), hashed with SHA-256 and signed with an Ed25519 key that is created on
first use and kept in the git-ignored `instance/keys/` folder.

This shows that a Passport has not been altered since TangTua issued it. It is a
prototype: there is no key rotation, hardware protection or certificate chain,
and it makes no claim of bank-grade security. Only the `cryptography` library's
primitives are used; there is no custom cryptography here.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
from typing import Any, Optional

import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from sqlalchemy.orm import Session

from lib import clock, config, db
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.signing")

# Keys that are not part of what is signed: they differ per viewer or per request.
UNSIGNED_KEYS = ("integrity", "file_url", "generated_at", "share")
_TAMPER_PREFIX = "tamper_original:"

_key_lock = threading.Lock()
_key_cache: dict[str, Ed25519PrivateKey] = {}


# --- Keys -------------------------------------------------------------------


def _private_key() -> Ed25519PrivateKey:
    path = config.KEY_DIR / "passport_ed25519.pem"
    cache_key = str(path)
    with _key_lock:
        if cache_key in _key_cache:
            return _key_cache[cache_key]
        if path.exists():
            key = serialization.load_pem_private_key(path.read_bytes(), password=None)
            if not isinstance(key, Ed25519PrivateKey):
                raise RuntimeError(f"{path} is not an Ed25519 private key")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            key = Ed25519PrivateKey.generate()
            path.write_bytes(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            os.chmod(path, 0o600)
            logger.info("Created a new Passport signing key at %s", path)
        _key_cache[cache_key] = key
        return key


def _public_raw(key: Optional[Ed25519PrivateKey] = None) -> bytes:
    return (key or _private_key()).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def public_key_b64() -> str:
    return base64.b64encode(_public_raw()).decode("ascii")


def key_id() -> str:
    return hashlib.sha256(_public_raw()).hexdigest()[:16]


# --- Canonical form ---------------------------------------------------------


def signable(value: Any) -> Any:
    """Copy of a Passport dict without the keys that are never signed."""
    if isinstance(value, dict):
        return {k: signable(v) for k, v in value.items() if k not in UNSIGNED_KEYS}
    if isinstance(value, list):
        return [signable(v) for v in value]
    return value


def canonical_bytes(value: Any) -> bytes:
    """RFC 8785 canonical JSON. Money is whole baht, so numbers are stable."""
    return rfc8785.dumps(value)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sign_bytes(data: bytes) -> str:
    return base64.b64encode(_private_key().sign(data)).decode("ascii")


def verify_bytes(data: bytes, signature_b64: str, public_key_b64_value: str) -> bool:
    """True when the signature matches. Never raises on bad input."""
    try:
        public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64_value))
        public_key.verify(base64.b64decode(signature_b64), data)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def verify_payload(payload: dict, signature_b64: str, public_key_b64_value: str) -> bool:
    """Check a Passport dict against a signature, for anyone holding the public key."""
    try:
        data = canonical_bytes(signable(payload))
    except Exception:  # noqa: BLE001 - anything uncanonicalisable is simply not valid
        return False
    return verify_bytes(data, signature_b64, public_key_b64_value)


# --- Snapshots --------------------------------------------------------------


def attach_integrity(session: Session, worker_id: str, passport: dict) -> dict:
    """Sign the Passport (or reuse the existing signature if nothing changed).

    Called every time the Passport is built, so there is no "generate" step for
    the owner: new data means a new signed snapshot, automatically.
    """
    data = canonical_bytes(signable(passport))
    digest = sha256_hex(data)
    snapshot = (
        session.query(db.PassportSnapshot)
        # Same contents AND the current key: a snapshot signed by an older key is
        # never handed out next to the current public key.
        .filter_by(worker_id=worker_id, sha256=digest, key_id=key_id())
        .order_by(db.PassportSnapshot.created_at.desc())
        .first()
    )
    if snapshot is None:
        snapshot = db.PassportSnapshot(
            id=db.new_id("pp", 16),  # a public address, so it must not be guessable
            worker_id=worker_id,
            payload=data.decode("utf-8"),
            sha256=digest,
            signature=sign_bytes(data),
            key_id=key_id(),
            created_at=clock.now_iso(session),
        )
        session.add(snapshot)
        session.flush()
    passport["integrity"] = {
        "passport_id": snapshot.id,
        "sha256": snapshot.sha256,
        "signature": snapshot.signature,
        "public_key": public_key_b64(),
        "key_id": snapshot.key_id,
        "signed_at": snapshot.created_at,
        "verify_url": f"{config.BASE_URL}/verify/{snapshot.id}",
    }
    return passport


def verify_snapshot(session: Session, passport_id: str) -> Optional[dict]:
    """Recompute the hash of the stored Passport and check its signature.

    Returns None when there is no such Passport.
    """
    snapshot = session.get(db.PassportSnapshot, passport_id)
    if snapshot is None:
        return None
    payload: Any = None
    recomputed = ""
    hash_matches = False
    signature_valid = False
    try:
        payload = json.loads(snapshot.payload)
        data = canonical_bytes(payload)
        recomputed = sha256_hex(data)
        hash_matches = recomputed == snapshot.sha256
        signature_valid = snapshot.key_id == key_id() and verify_bytes(
            data, snapshot.signature, public_key_b64()
        )
    except Exception:  # noqa: BLE001 - an unreadable payload is a failed verification
        logger.exception("Could not verify passport %s", passport_id)
    return {
        "passport_id": snapshot.id,
        "valid": bool(hash_matches and signature_valid),
        "checks": {"hash_matches": hash_matches, "signature_valid": signature_valid},
        "sha256_signed": snapshot.sha256,
        "sha256_recomputed": recomputed,
        "signed_at": snapshot.created_at,
        "key_id": snapshot.key_id,
        "public_key": public_key_b64(),
        "tampered_demo": session.get(db.Setting, _TAMPER_PREFIX + snapshot.id) is not None,
        "payload": payload,
    }


# --- Tamper demo ------------------------------------------------------------


def tamper(
    session: Session,
    passport_id: str,
    field: str = "avg_monthly_income_thb",
    value: Optional[float] = None,
) -> Optional[dict]:
    """Demo only: edit one summary number in the stored copy so verification fails."""
    snapshot = session.get(db.PassportSnapshot, passport_id)
    if snapshot is None:
        return None
    payload = json.loads(snapshot.payload)
    summary = payload.get("summary", {})
    if field not in summary or isinstance(summary[field], (dict, list, str, bool)):
        raise ValueError(f"'{field}' is not a number in the Passport summary")
    old = summary[field]
    if value is None:
        value = round(min(old + 0.15, 1.0), 2) if isinstance(old, float) else int(old) + 7000
    if value == old:
        raise ValueError("The new value is the same as the old one")
    if session.get(db.Setting, _TAMPER_PREFIX + passport_id) is None:
        session.add(db.Setting(key=_TAMPER_PREFIX + passport_id, value=snapshot.payload))
    summary[field] = value
    snapshot.payload = canonical_bytes(payload).decode("utf-8")
    session.flush()
    return {"ok": True, "field": field, "old": old, "new": value}


def restore(session: Session, passport_id: str) -> Optional[dict]:
    """Undo the tamper demo."""
    snapshot = session.get(db.PassportSnapshot, passport_id)
    if snapshot is None:
        return None
    original = session.get(db.Setting, _TAMPER_PREFIX + passport_id)
    if original is not None:
        snapshot.payload = original.value
        session.delete(original)
        session.flush()
    return {"ok": True}


def latest_snapshot_id(session: Session, worker_id: str = DEMO_WORKER_ID) -> Optional[str]:
    snapshot = (
        session.query(db.PassportSnapshot)
        .filter_by(worker_id=worker_id)
        .order_by(db.PassportSnapshot.created_at.desc())
        .first()
    )
    return snapshot.id if snapshot else None
