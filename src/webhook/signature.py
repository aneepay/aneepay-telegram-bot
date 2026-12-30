"""HMAC-SHA256 verification for AneePay webhook requests."""

import hashlib
import hmac

from pydantic import SecretStr

SIGNATURE_HEADER = "X-AneePay-Signature"


def _secret_value(secret: SecretStr | str) -> str:
    if isinstance(secret, SecretStr):
        return secret.get_secret_value()
    return secret


def compute_signature(secret: SecretStr | str, raw_body: bytes) -> str:
    """Return lowercase hex HMAC-SHA256 of the raw request body."""
    key = _secret_value(secret).encode("utf-8")
    return hmac.new(key, raw_body, hashlib.sha256).hexdigest()


def verify_signature(secret: SecretStr | str, raw_body: bytes, signature: str | None) -> bool:
    """Verify a hex signature in constant time over the raw body bytes."""
    if not signature:
        return False
    candidate = signature.strip()
    if not candidate:
        return False
    expected = compute_signature(secret, raw_body)
    try:
        candidate_bytes = candidate.lower().encode("ascii")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(expected.encode("ascii"), candidate_bytes)
