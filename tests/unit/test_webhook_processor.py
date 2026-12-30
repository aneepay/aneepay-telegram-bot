"""Webhook processor transition and out-of-order tests."""

from src.repository import PaymentStatus, WebhookEvent, WebhookEventStatus
from src.services.webhook_processor import WebhookProcessor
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


def _processor(env) -> WebhookProcessor:
    return WebhookProcessor(env.repository, env.invite_service, env.revoke_service)


async def _store_event(
    env,
    raw: str,
    *,
    event_id: str,
    event_type: str,
    payment_id: str = PAYMENT_ID,
) -> WebhookEvent:
    await env.repository.insert_webhook_event(event_id, event_type, payment_id, raw.encode(), now=1000)
    event = await env.repository.get_webhook_event(event_id)
    assert event is not None
    return event


async def _create_payment(env, *, status: PaymentStatus = PaymentStatus.PENDING, user_id: int = 42):
    await env.repository.create_payment(PAYMENT_ID, "demo", user_id, now=1000)
    if status != PaymentStatus.PENDING:
        await env.repository.update_status(PAYMENT_ID, status, now=1001)
    payment = await env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    return payment


async def test_confirmed_pending_grants_invite_sends_link_and_marks_processed(payment_env) -> None:
    await _create_payment(payment_env)
    event = await _store_event(
        payment_env,
        CONFIRMED_RAW,
        event_id=CONFIRMED_EVENT_ID,
        event_type="payment.confirmed",
    )

    outcome = await _processor(payment_env).process_event(event, now=2000)

    assert outcome == WebhookEventStatus.PROCESSED
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.GRANTED
    assert payment.invite_link == "https://t.me/+invite"
    assert payment.invite_expires_at == 2000 + 24 * 3600
    assert payment_env.bot.call_names == ["create_chat_invite_link", "send_message"]
    sent = payment_env.bot.calls_named("send_message")[0]
    assert sent["chat_id"] == 42
    assert "https://t.me/+invite" in str(sent["text"])


async def test_legacy_confirmed_grants_invite(payment_env) -> None:
    await _create_payment(payment_env)
    event = await _store_event(
        payment_env,
        LEGACY_RAW,
        event_id=PAYMENT_ID,
        event_type="legacy",
    )

    outcome = await _processor(payment_env).process_event(event, now=2000)

    assert outcome == WebhookEventStatus.PROCESSED
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.GRANTED
    assert payment_env.bot.call_names == ["create_chat_invite_link", "send_message"]


async def test_confirmed_paid_payment_creates_invite(payment_env) -> None:
    await _create_payment(payment_env, status=PaymentStatus.PAID)
    event = await _store_event(
        payment_env,
        CONFIRMED_RAW,
        event_id=CONFIRMED_EVENT_ID,
        event_type="payment.confirmed",
    )

    outcome = await _processor(payment_env).process_event(event, now=2000)

    assert outcome == WebhookEventStatus.PROCESSED
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.GRANTED


async def test_repeated_processing_uses_saved_invite_without_creating_a_new_one(payment_env) -> None:
    await _create_payment(payment_env)
    first_event = await _store_event(
        payment_env,
        CONFIRMED_RAW,
        event_id=CONFIRMED_EVENT_ID,
        event_type="payment.confirmed",
    )
    processor = _processor(payment_env)
    await processor.process_event(first_event, now=2000)
    second_raw = CONFIRMED_RAW.replace(CONFIRMED_EVENT_ID, "11111111-1111-4111-8111-111111111111")
    second_event = await _store_event(
        payment_env,
        second_raw,
        event_id="11111111-1111-4111-8111-111111111111",
        event_type="payment.confirmed",
    )

    outcome = await processor.process_event(second_event, now=3000)

    assert outcome == WebhookEventStatus.PROCESSED
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.invite_link == "https://t.me/+invite"
    assert payment_env.bot.call_names.count("create_chat_invite_link") == 1
    assert payment_env.bot.call_names.count("send_message") == 2


async def test_unknown_payment_is_ignored_without_side_effects(payment_env) -> None:
    event = await _store_event(
        payment_env,
        CONFIRMED_RAW,
        event_id=CONFIRMED_EVENT_ID,
        event_type="payment.confirmed",
    )

    outcome = await _processor(payment_env).process_event(event, now=2000)

    assert outcome == WebhookEventStatus.IGNORED
    assert payment_env.bot.calls == []


async def test_late_confirmation_after_refund_is_ignored(payment_env) -> None:
    await _create_payment(payment_env)
    refund = await _store_event(
        payment_env,
        REFUND_FULL_RAW,
        event_id=REFUND_FULL_EVENT_ID,
        event_type="payment.refunded",
    )
    confirmed = await _store_event(
        payment_env,
        CONFIRMED_RAW,
        event_id=CONFIRMED_EVENT_ID,
        event_type="payment.confirmed",
    )
    processor = _processor(payment_env)

    refund_outcome = await processor.process_event(refund, now=2000)
    confirmed_outcome = await processor.process_event(confirmed, now=2001)

    assert refund_outcome == WebhookEventStatus.PROCESSED
    assert confirmed_outcome == WebhookEventStatus.IGNORED
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.REFUNDED
    assert payment_env.bot.calls == []


async def test_full_refund_of_granted_payment_revokes_access(payment_env) -> None:
    await _create_payment(payment_env, status=PaymentStatus.GRANTED)
    event = await _store_event(
        payment_env,
        REFUND_FULL_RAW,
        event_id=REFUND_FULL_EVENT_ID,
        event_type="payment.refunded",
    )

    outcome = await _processor(payment_env).process_event(event, now=2000)

    assert outcome == WebhookEventStatus.PROCESSED
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.REVOKED
    assert payment_env.bot.call_names == ["ban_chat_member", "unban_chat_member"]


async def test_partial_refund_keeps_access_and_marks_processed(payment_env) -> None:
    await _create_payment(payment_env, status=PaymentStatus.GRANTED)
    event = await _store_event(
        payment_env,
        REFUND_PARTIAL_RAW,
        event_id=REFUND_PARTIAL_EVENT_ID,
        event_type="payment.refunded",
    )

    outcome = await _processor(payment_env).process_event(event, now=2000)

    assert outcome == WebhookEventStatus.PROCESSED
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.GRANTED
    assert payment_env.bot.calls == []


async def test_subscription_cancelled_revokes_granted_payment(payment_env) -> None:
    await _create_payment(payment_env, status=PaymentStatus.GRANTED)
    event = await _store_event(
        payment_env,
        CANCELLED_RAW,
        event_id=CANCELLED_EVENT_ID,
        event_type="subscription.cancelled",
    )

    outcome = await _processor(payment_env).process_event(event, now=2000)

    assert outcome == WebhookEventStatus.PROCESSED
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.REVOKED
    assert payment_env.bot.call_names == ["ban_chat_member", "unban_chat_member"]


async def test_subscription_cancelled_pending_payment_marks_revoked_without_ban(payment_env) -> None:
    await _create_payment(payment_env, status=PaymentStatus.PENDING)
    event = await _store_event(
        payment_env,
        CANCELLED_RAW,
        event_id=CANCELLED_EVENT_ID,
        event_type="subscription.cancelled",
    )

    outcome = await _processor(payment_env).process_event(event, now=2000)

    assert outcome == WebhookEventStatus.PROCESSED
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.REVOKED
    assert payment_env.bot.calls == []
