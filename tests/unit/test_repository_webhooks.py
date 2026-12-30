"""Repository tests for webhook events and conditional payment transitions."""

import pytest

from src.repository import PaymentStatus, WebhookEventStatus


async def test_insert_webhook_event_deduplicates_by_event_id(payment_env) -> None:
    first = await payment_env.repository.insert_webhook_event(
        "evt-1",
        "payment.confirmed",
        "pay-1",
        b'{"version":2}',
        now=1000,
    )
    second = await payment_env.repository.insert_webhook_event(
        "evt-1",
        "payment.confirmed",
        "pay-1",
        b'{"version":2}',
        now=1001,
    )

    assert first is True
    assert second is False
    event = await payment_env.repository.get_webhook_event("evt-1")
    assert event is not None
    assert event.status == WebhookEventStatus.RECEIVED
    assert event.received_at == 1000
    assert event.attempts == 0
    assert event.raw_body == b'{"version":2}'


async def test_pending_events_include_received_and_failed_with_attempts_left(payment_env) -> None:
    repo = payment_env.repository
    await repo.insert_webhook_event("evt-1", "legacy", "pay-1", b"{}", now=1001)
    await repo.insert_webhook_event("evt-2", "legacy", "pay-2", b"{}", now=1002)
    failed = await repo.record_webhook_event_failure("evt-2", "boom", exhausted=False, now=1003)

    pending = await repo.get_pending_webhook_events(max_attempts=2)

    assert failed is not None
    assert failed.status == WebhookEventStatus.RECEIVED
    assert failed.attempts == 1
    assert failed.last_error == "boom"
    assert [event.event_id for event in pending] == ["evt-1", "evt-2"]

    processed = await repo.mark_webhook_event_processed("evt-1", WebhookEventStatus.PROCESSED, now=1004)
    assert processed is not None
    assert processed.status == WebhookEventStatus.PROCESSED
    assert processed.processed_at == 1004
    assert processed.last_error is None
    assert [event.event_id for event in await repo.get_pending_webhook_events(2)] == ["evt-2"]


async def test_exhausted_failed_event_is_not_returned_again(payment_env) -> None:
    repo = payment_env.repository
    await repo.insert_webhook_event("evt-1", "legacy", "pay-1", b"{}", now=1000)

    failed = await repo.record_webhook_event_failure("evt-1", "boom", exhausted=True, now=1001)

    assert failed is not None
    assert failed.status == WebhookEventStatus.FAILED
    assert failed.attempts == 1
    assert failed.processed_at == 1001
    assert await repo.get_pending_webhook_events(max_attempts=1) == []


async def test_processed_event_cannot_be_overwritten(payment_env) -> None:
    repo = payment_env.repository
    await repo.insert_webhook_event("evt-1", "legacy", "pay-1", b"{}", now=1000)
    await repo.mark_webhook_event_processed("evt-1", WebhookEventStatus.IGNORED, now=1001)

    assert await repo.mark_webhook_event_processed("evt-1", WebhookEventStatus.PROCESSED, now=1002) is None
    assert await repo.record_webhook_event_failure("evt-1", "x", exhausted=True) is None
    with pytest.raises(ValueError):
        await repo.mark_webhook_event_processed("evt-1", WebhookEventStatus.RECEIVED)


async def test_transition_status_respects_allowed_source_states(payment_env) -> None:
    repo = payment_env.repository
    await repo.create_payment("pay-1", "demo", 42, now=1000)

    assert await repo.transition_status("pay-1", (PaymentStatus.PAID,), PaymentStatus.GRANTED, now=1001) is None
    paid = await repo.transition_status("pay-1", (PaymentStatus.PENDING,), PaymentStatus.PAID, now=1002)
    assert paid is not None
    assert paid.status == PaymentStatus.PAID
    assert paid.updated_at == 1002


async def test_grant_with_invite_only_applies_to_paid_payment(payment_env) -> None:
    repo = payment_env.repository
    await repo.create_payment("pay-1", "demo", 42, now=1000)

    assert await repo.grant_with_invite("pay-1", "https://t.me/+a", 5000, now=1001) is None

    await repo.transition_status("pay-1", (PaymentStatus.PENDING,), PaymentStatus.PAID, now=1002)
    granted = await repo.grant_with_invite("pay-1", "https://t.me/+a", 5000, now=1003)

    assert granted is not None
    assert granted.status == PaymentStatus.GRANTED
    assert granted.invite_link == "https://t.me/+a"
    assert granted.invite_expires_at == 5000
    assert await repo.grant_with_invite("pay-1", "https://t.me/+b", 6000, now=1004) is None


async def test_ping_returns_false_when_database_is_closed(payment_env) -> None:
    repo = payment_env.repository

    assert await repo.ping() is True
    await payment_env.database.close()
    assert await repo.ping() is False
