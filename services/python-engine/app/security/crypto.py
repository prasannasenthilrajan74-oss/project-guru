"""Field-level envelope encryption (AES-256-GCM + HKDF-SHA256) and audit hash chaining."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ENVELOPE_PREFIX = "enc:v1:"
GENESIS_HASH = "0" * 64
_JSON_BLOB_CONTEXT = "json-blob-v1"
_DEV_FALLBACK_KEY = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

USING_DEV_FALLBACK_KEY: bool = False


def _is_hex_64(value: str) -> bool:
    return len(value) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in value)


def _try_decode_base64_key(value: str) -> bytes | None:
    if len(value) not in (43, 44) and not value.endswith("="):
        return None
    padded = value + "=" * (-len(value) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded = decoder(padded.encode("ascii"))
        except Exception:
            continue
        reencoded_std = base64.b64encode(decoded).decode("ascii")
        reencoded_url = base64.urlsafe_b64encode(decoded).decode("ascii")
        if padded in (reencoded_std, reencoded_url) and (len(decoded) == 32 or (value.endswith("=") and len(decoded) >= 16)):
            return decoded
    return None


def _parse_master_key(raw_key: str) -> bytes:
    cleaned = raw_key.strip()
    if _is_hex_64(cleaned):
        return bytes.fromhex(cleaned)
    b64_bytes = _try_decode_base64_key(cleaned)
    if b64_bytes is not None:
        return b64_bytes
    if len(cleaned) >= 16:
        return hashlib.sha256(cleaned.encode("utf-8")).digest()
    raise ValueError("FIELD_ENCRYPTION_KEY must be 64 hex chars, 32-byte base64, or a secret of at least 16 characters")


def _compute_kid(master_key: bytes) -> str:
    return hashlib.sha256(master_key).hexdigest()[:8]


def _resolve_keyring() -> tuple[str, bytes, dict[str, bytes], bool]:
    global USING_DEV_FALLBACK_KEY
    app_env = os.getenv("APP_ENV", "development").strip().lower()
    primary_raw = os.getenv("FIELD_ENCRYPTION_KEY", "").strip()
    using_fallback = False

    if not primary_raw:
        if app_env == "production":
            raise RuntimeError("FIELD_ENCRYPTION_KEY must be set when APP_ENV=production")
        primary_raw = _DEV_FALLBACK_KEY
        using_fallback = True

    USING_DEV_FALLBACK_KEY = using_fallback
    primary_master = _parse_master_key(primary_raw)
    primary_kid = _compute_kid(primary_master)
    keys: dict[str, bytes] = {primary_kid: primary_master}

    prev_raw = os.getenv("FIELD_ENCRYPTION_PREVIOUS_KEYS", "").strip()
    if prev_raw:
        for entry in prev_raw.split(","):
            candidate = entry.strip()
            if not candidate:
                continue
            prev_master = _parse_master_key(candidate)
            keys[_compute_kid(prev_master)] = prev_master

    return primary_kid, primary_master, keys, using_fallback


def is_using_dev_fallback_key() -> bool:
    """Return True when FIELD_ENCRYPTION_KEY is unset in non-production and the dev fallback key is active."""
    _, _, _, using_fallback = _resolve_keyring()
    return using_fallback


def _derive_subkey(master_key: bytes, context: str, kid: str) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=kid.encode("utf-8"),
        info=context.encode("utf-8"),
    )
    return hkdf.derive(master_key)


def _allow_plaintext_default(allow_plaintext: bool | None) -> bool:
    if allow_plaintext is not None:
        return allow_plaintext
    return os.getenv("APP_ENV", "development").strip().lower() != "production"


def is_encrypted_blob(value: str | None) -> bool:
    """Check whether a stored string uses the enc:v1: AES-GCM envelope prefix."""
    return isinstance(value, str) and value.startswith(ENVELOPE_PREFIX)


def _encrypt_bytes(plaintext: bytes, context: str, aad: str) -> str:
    kid, master_key, _, _ = _resolve_keyring()
    subkey = _derive_subkey(master_key, context, kid)
    nonce = os.urandom(12)
    ct_and_tag = AESGCM(subkey).encrypt(nonce, plaintext, aad.encode("utf-8"))
    token = base64.urlsafe_b64encode(nonce + ct_and_tag).decode("ascii").rstrip("=")
    return f"{ENVELOPE_PREFIX}{kid}:{token}"


def _decrypt_bytes(envelope: str, context: str, aad: str) -> bytes:
    if not is_encrypted_blob(envelope):
        raise ValueError("Value is not an encrypted envelope")
    rest = envelope[len(ENVELOPE_PREFIX) :]
    if ":" not in rest:
        raise ValueError("Malformed encrypted envelope")
    kid, b64_payload = rest.split(":", 1)
    if not kid or not b64_payload:
        raise ValueError("Malformed encrypted envelope")

    _, _, keys, _ = _resolve_keyring()
    master_key = keys.get(kid)
    if master_key is None:
        raise ValueError(f"Unknown encryption key ID: {kid}")

    padded = b64_payload + "=" * (-len(b64_payload) % 4)
    blob = base64.urlsafe_b64decode(padded.encode("ascii"))
    if len(blob) < 28:
        raise ValueError("Encrypted envelope payload is truncated")
    nonce, ct_and_tag = blob[:12], blob[12:]
    subkey = _derive_subkey(master_key, context, kid)
    return AESGCM(subkey).decrypt(nonce, ct_and_tag, aad.encode("utf-8"))


def encrypt_json_blob(data: dict[str, Any], aad: str) -> str:
    """Serialize a dictionary as JSON and encrypt it under AES-256-GCM with AAD binding."""
    encoded = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return _encrypt_bytes(encoded, _JSON_BLOB_CONTEXT, aad)


def decrypt_json_blob(raw: str, aad: str, *, allow_plaintext: bool | None = None) -> dict[str, Any]:
    """Decrypt an enc:v1 JSON envelope, or parse plaintext JSON only when allow_plaintext is enabled."""
    if not is_encrypted_blob(raw):
        if _allow_plaintext_default(allow_plaintext):
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("Expected JSON object payload")
            return parsed
        raise ValueError("Plaintext JSON payload is rejected when allow_plaintext=False")
    plaintext = _decrypt_bytes(raw, _JSON_BLOB_CONTEXT, aad)
    parsed = json.loads(plaintext.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object payload")
    return parsed


def encrypt_text_secret(plaintext: str, context: str, aad: str) -> str:
    """Encrypt a sensitive text secret (e.g., TOTP MFA seed) with domain-separated HKDF subkey and AAD."""
    return _encrypt_bytes(plaintext.encode("utf-8"), context, aad)


def decrypt_text_secret(value: str, context: str, aad: str, *, allow_plaintext: bool | None = None) -> str:
    """Decrypt an enc:v1 text secret, or return legacy plaintext only when allow_plaintext is enabled."""
    if not is_encrypted_blob(value):
        if _allow_plaintext_default(allow_plaintext):
            return value
        raise ValueError("Plaintext secret is rejected when allow_plaintext=False")
    return _decrypt_bytes(value, context, aad).decode("utf-8")


def compute_audit_chain_hash(
    prev_hash: str,
    actor_id: str,
    action: str,
    resource_type: str,
    resource_id: str | None,
    company_id: str | None,
    reason: str | None,
    created_at: str,
) -> str:
    """Compute canonical SHA-256 hash linking an audit row to its predecessor."""
    canonical = json.dumps(
        [
            prev_hash or "",
            actor_id or "",
            action or "",
            resource_type or "",
            resource_id,
            company_id,
            reason,
            created_at or "",
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_audit_chain(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify chronological local_audit hash chain integrity across all provided rows."""
    expected_prev = GENESIS_HASH
    for idx, row in enumerate(rows):
        row_id = row.get("id")
        prev_hash = row.get("prev_hash")
        entry_hash = row.get("entry_hash")
        if not prev_hash or not entry_hash:
            return {"valid": False, "checked_rows": idx + 1, "broken_index": idx, "broken_id": row_id}
        if not hmac.compare_digest(prev_hash, expected_prev):
            return {"valid": False, "checked_rows": idx + 1, "broken_index": idx, "broken_id": row_id}
        computed = compute_audit_chain_hash(
            prev_hash=prev_hash,
            actor_id=row.get("actor_id") or "",
            action=row.get("action") or "",
            resource_type=row.get("resource_type") or "",
            resource_id=row.get("resource_id"),
            company_id=row.get("company_id"),
            reason=row.get("reason"),
            created_at=row.get("created_at") or "",
        )
        if not hmac.compare_digest(entry_hash, computed):
            return {"valid": False, "checked_rows": idx + 1, "broken_index": idx, "broken_id": row_id}
        expected_prev = entry_hash
    return {"valid": True, "checked_rows": len(rows), "broken_index": None, "broken_id": None}
