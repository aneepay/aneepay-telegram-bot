"""Access revocation service tests."""

import pytest
from aiogram.exceptions import TelegramBadRequest

from src.repository import PaymentStatus
from tests.webhook_fixtures import PAYMENT_ID


def _telegram_bad_request(message: str = "Bad Request") -> TelegramBadRequest:
    return TelegramBadRequest(method=object(), message=message)  # type: ignore[arg-type]


async def test_revoke_granted_payment_bans_unbans_and_marks_revoked(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    await payment_env.repository.update_status(PAYMENT_ID, PaymentStatus.GRANTED, now=1001)

    updated = await payment_env.revoke_service.revoke(PAYMENT_ID, now=2000)

    assert updated is not None
    assert updated.status == PaymentStatus.REVOKED
    assert updated.updated_at == 2000
    assert payment_env.bot.call_names == ["ban_chat_member", "unban_chat_member"]
    assert payment_env.bot.calls_named("ban_chat_member")[0] == {
        "chat_id": payment_env.settings.channel_id,
        "user_id": 42,
    }
    assert payment_env.bot.calls_named("unban_chat_member")[0] == {
        "chat_id": payment_env.settings.channel_id,
        "user_id": 42,
    }


async def test_revoke_treats_telegram_bad_request_idempotently(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    await payment_env.repository.update_status(PAYMENT_ID, PaymentStatus.GRANTED, now=1001)
    payment_env.bot.ban_error = _telegram_bad_request("user not found")
    payment_env.bot.unban_error = _telegram_bad_request("user not found")

    updated = await payment_env.revoke_service.revoke(PAYMENT_ID, now=2000)

    assert updated is not None
    assert updated.status == PaymentStatus.REVOKED


async def test_revoke_keeps_granted_status_when_telegram_is_temporarily_unavailable(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    await payment_env.repository.update_status(PAYMENT_ID, PaymentStatus.GRANTED, now=1001)
    payment_env.bot.ban_error = RuntimeError("network down")

    with pytest.raises(RuntimeError):
        await payment_env.revoke_service.revoke(PAYMENT_ID, now=2000)

    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.GRANTED


async def test_revoke_pending_payment_uses_requested_status_without_ban(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)

    refunded = await payment_env.revoke_service.revoke(
        PAYMENT_ID,
        pending_status=PaymentStatus.REFUNDED,
        now=2000,
    )

    assert refunded is not None
    assert refunded.status == PaymentStatus.REFUNDED
    assert payment_env.bot.calls == []


async def test_revoke_paid_payment_marks_revoked_without_ban(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    await payment_env.repository.update_status(PAYMENT_ID, PaymentStatus.PAID, now=1001)

    updated = await payment_env.revoke_service.revoke(PAYMENT_ID, now=2000)

    assert updated is not None
    assert updated.status == PaymentStatus.REVOKED
    assert payment_env.bot.calls == []


async def test_revoke_terminal_and_unknown_payments_is_noop(payment_env) -> None:
    assert await payment_env.revoke_service.revoke("missing") is None

    for index, status in enumerate(
        (PaymentStatus.REVOKED, PaymentStatus.REFUNDED, PaymentStatus.EXPIRED),
    ):
        payment_id = f"pay-{index}"
        await payment_env.repository.create_payment(payment_id, f"slug-{index}", 42, now=1000)
        await payment_env.repository.update_status(payment_id, status, now=1001)

        updated = await payment_env.revoke_service.revoke(payment_id, now=2000)

        assert updated is not None
        assert updated.status == status
    assert payment_env.bot.calls == []
