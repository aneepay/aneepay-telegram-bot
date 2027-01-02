"""Webhook HMAC signature tests."""

import pytest
from pydantic import SecretStr

from src.webhook.signature import compute_signature, verify_signature
from tests.webhook_fixtures import (
    CONFIRMED_RAW,
    CONFIRMED_SIGNATURE,
    GOLDEN_SECRET,
    LEGACY_RAW,
    LEGACY_SIGNATURE,
)


@pytest.mark.parametrize(
    ("secret", "raw", "expected"),
    [
        (GOLDEN_SECRET, CONFIRMED_RAW, CONFIRMED_SIGNATURE),
        (GOLDEN_SECRET, LEGACY_RAW, LEGACY_SIGNATURE),
    ],
)
def test_compute_signature_matches_golden_vectors(secret: str, raw: str, expected: str) -> None:
    assert compute_signature(secret, raw.encode("utf-8")) == expected


def test_verify_signature_accepts_secret_str_and_secret_str_wrapper() -> None:
    body = CONFIRMED_RAW.encode("utf-8")

    assert verify_signature(GOLDEN_SECRET, body, CONFIRMED_SIGNATURE) is True
    assert verify_signature(SecretStr(GOLDEN_SECRET), body, CONFIRMED_SIGNATURE) is True
    assert verify_signature(GOLDEN_SECRET, body, CONFIRMED_SIGNATURE.upper()) is True
    assert verify_signature(GOLDEN_SECRET, body, f" {CONFIRMED_SIGNATURE} ") is True


def test_verify_signature_rejects_changed_body_secret_or_missing_header() -> None:
    body = CONFIRMED_RAW.encode("utf-8")
    tampered = body[:-1] + b"X"

    assert verify_signature(GOLDEN_SECRET, tampered, CONFIRMED_SIGNATURE) is False
    assert verify_signature(f"{GOLDEN_SECRET}-wrong", body, CONFIRMED_SIGNATURE) is False
    assert verify_signature(GOLDEN_SECRET, body, None) is False
    assert verify_signature(GOLDEN_SECRET, body, "") is False
    assert verify_signature(GOLDEN_SECRET, body, "not-hex") is False
    assert verify_signature(GOLDEN_SECRET, body, "signature") is False
