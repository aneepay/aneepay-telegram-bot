"""Webhook v2 and legacy v1 payload parser tests."""

import json

import pytest

from src.webhook.schemas import (
    EventKind,
    UnsupportedEventTypeError,
    WebhookPayloadError,
    parse_webhook_payload,
)
from tests.webhook_fixtures import (
    CANCELLED_EVENT_ID,
    CANCELLED_RAW,
    CONFIRMED_EVENT_ID,
    CONFIRMED_RAW,
    LEGACY_RAW,
    PAYMENT_ID,
    REFUND_FULL_EVENT_ID,
    REFUND_FULL_RAW,
    REFUND_PARTIAL_EVENT_ID,
    REFUND_PARTIAL_RAW,
)


def test_parses_v2_payment_confirmed() -> None:
    parsed = parse_webhook_payload(CONFIRMED_RAW.encode())

    assert parsed.event_id == CONFIRMED_EVENT_ID
    assert parsed.event_type == "payment.confirmed"
    assert parsed.kind == EventKind.PAYMENT_CONFIRMED
    assert parsed.payment_id == PAYMENT_ID
    assert parsed.is_full is None


def test_parses_v2_payment_refunded_full_and_partial() -> None:
    full = parse_webhook_payload(REFUND_FULL_RAW.encode())
    partial = parse_webhook_payload(REFUND_PARTIAL_RAW.encode())

    assert full.event_id == REFUND_FULL_EVENT_ID
    assert full.event_type == "payment.refunded"
    assert full.kind == EventKind.PAYMENT_REFUNDED
    assert full.is_full is True
    assert partial.event_id == REFUND_PARTIAL_EVENT_ID
    assert partial.is_full is False


def test_parses_v2_subscription_cancelled() -> None:
    parsed = parse_webhook_payload(CANCELLED_RAW.encode())

    assert parsed.event_id == CANCELLED_EVENT_ID
    assert parsed.event_type == "subscription.cancelled"
    assert parsed.kind == EventKind.SUBSCRIPTION_CANCELLED
    assert parsed.payment_id == PAYMENT_ID


def test_parses_legacy_v1_success_as_confirmed() -> None:
    parsed = parse_webhook_payload(LEGACY_RAW.encode())

    assert parsed.event_id == PAYMENT_ID
    assert parsed.event_type == "legacy"
    assert parsed.kind == EventKind.PAYMENT_CONFIRMED
    assert parsed.payment_id == PAYMENT_ID


@pytest.mark.parametrize("raw", [b"", b"not json", b"[]", b"null"])
def test_rejects_malformed_json(raw: bytes) -> None:
    with pytest.raises(WebhookPayloadError):
        parse_webhook_payload(raw)


def test_rejects_unknown_event_type() -> None:
    payload = json.loads(CONFIRMED_RAW)
    payload["event_type"] = "subscription.started"

    with pytest.raises(UnsupportedEventTypeError):
        parse_webhook_payload(json.dumps(payload))


def test_rejects_v2_extra_field() -> None:
    payload = json.loads(CONFIRMED_RAW)
    payload["unexpected"] = True

    with pytest.raises(WebhookPayloadError):
        parse_webhook_payload(json.dumps(payload))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("version", 1),
        ("payment_id", "not-a-uuid"),
        ("operation_id", 123),
        ("chain_id", "137"),
        ("is_sandbox", "false"),
        ("network", "ethereum"),
        ("fee", "-1"),
        ("timestamp", "2026-12-20T12:34:56+00:00"),
    ],
)
def test_rejects_invalid_v2_field_values(field: str, value: object) -> None:
    payload = json.loads(CONFIRMED_RAW)
    payload[field] = value

    with pytest.raises(WebhookPayloadError):
        parse_webhook_payload(json.dumps(payload))


def test_rejects_empty_payouts_when_present() -> None:
    payload = json.loads(CONFIRMED_RAW)
    payload["payouts"] = []

    with pytest.raises(WebhookPayloadError):
        parse_webhook_payload(json.dumps(payload))


def test_rejects_invalid_legacy_payload() -> None:
    payload = json.loads(LEGACY_RAW)
    payload["status"] = "failed"
    with pytest.raises(WebhookPayloadError):
        parse_webhook_payload(json.dumps(payload))

    extra = json.loads(LEGACY_RAW)
    extra["event_type"] = "payment.confirmed"
    extra["version"] = 2
    with pytest.raises(WebhookPayloadError):
        parse_webhook_payload(json.dumps(extra))
