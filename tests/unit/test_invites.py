"""Invite service tests."""

from typing import TYPE_CHECKING

import pytest
from aiogram.exceptions import TelegramBadRequest

from src.handlers import texts
from src.repository import PaymentStatus
from src.services.invites import InviteError, InviteService
from tests.webhook_fixtures import PAYMENT_ID

if TYPE_CHECKING:
    from tests.conftest import FakeBot

FUTURE_EXPIRY = 4_102_444_800


def _telegram_bad_request(message: str = "Bad Request") -> TelegramBadRequest:
    return TelegramBadRequest(method=object(), message=message)  # type: ignore[arg-type]


async def test_create_invite_passes_member_limit_ttl_and_name(payment_env) -> None:
    service: InviteService = payment_env.invite_service
    bot: FakeBot = payment_env.bot

    link, expires_at = await service.create_invite(PAYMENT_ID, now=1000)

    assert link == "https://t.me/+invite"
    assert expires_at == 1000 + 24 * 3600
    call = bot.calls_named("create_chat_invite_link")[0]
    assert call["chat_id"] == payment_env.settings.channel_id
    assert call["member_limit"] == 1
    assert call["expire_date"] == expires_at
    assert str(call["name"]).startswith("aneepay-")
    assert len(str(call["name"])) <= 32


async def test_create_invite_wraps_telegram_errors(payment_env) -> None:
    payment_env.bot.create_error = RuntimeError("down")

    with pytest.raises(InviteError) as exc_info:
        await payment_env.invite_service.create_invite(PAYMENT_ID, now=1000)
    assert isinstance(exc_info.value.__cause__, RuntimeError)


async def test_ensure_invite_returns_existing_active_granted_invite(payment_env) -> None:
    payment = await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    payment = await payment_env.repository.update_status(PAYMENT_ID, PaymentStatus.GRANTED, now=1001)
    payment = await payment_env.repository.set_invite(PAYMENT_ID, "https://t.me/+active", FUTURE_EXPIRY, now=1002)

    updated, created = await payment_env.invite_service.ensure_invite(payment, now=1003)

    assert created is False
    assert updated == payment
    assert payment_env.bot.calls == []


async def test_ensure_invite_grants_paid_payment(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    payment = await payment_env.repository.update_status(PAYMENT_ID, PaymentStatus.PAID, now=1001)

    updated, created = await payment_env.invite_service.ensure_invite(payment, now=1002)

    assert created is True
    assert updated.status == PaymentStatus.GRANTED
    assert updated.invite_link == "https://t.me/+invite"
    assert updated.invite_expires_at == 1002 + 24 * 3600


async def test_ensure_invite_reissues_expired_granted_invite(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    await payment_env.repository.update_status(PAYMENT_ID, PaymentStatus.GRANTED, now=1001)
    payment = await payment_env.repository.set_invite(PAYMENT_ID, "https://t.me/+old", 1500, now=1002)

    updated, created = await payment_env.invite_service.ensure_invite(payment, now=2000)

    assert created is True
    assert updated.status == PaymentStatus.GRANTED
    assert updated.invite_link == "https://t.me/+invite"
    assert updated.invite_expires_at == 2000 + 24 * 3600
    assert payment_env.bot.call_names == ["revoke_chat_invite_link", "create_chat_invite_link"]
    assert payment_env.bot.calls_named("revoke_chat_invite_link")[0]["invite_link"] == "https://t.me/+old"


async def test_reissue_continues_when_old_invite_revoke_fails_best_effort(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    await payment_env.repository.update_status(PAYMENT_ID, PaymentStatus.GRANTED, now=1001)
    payment = await payment_env.repository.set_invite(PAYMENT_ID, "https://t.me/+old", 1500, now=1002)
    payment_env.bot.revoke_error = RuntimeError("telegram error")

    updated, created = await payment_env.invite_service.ensure_invite(payment, now=2000)

    assert created is True
    assert updated.invite_link == "https://t.me/+invite"


async def test_ensure_invite_ignores_pending_and_terminal_payments(payment_env) -> None:
    for index, status in enumerate(
        (PaymentStatus.PENDING, PaymentStatus.REVOKED, PaymentStatus.REFUNDED, PaymentStatus.EXPIRED),
    ):
        payment = await payment_env.repository.create_payment(f"pay-{index}", f"slug-{index}", 42, now=1000)
        if status != PaymentStatus.PENDING:
            payment = await payment_env.repository.update_status(payment.payment_id, status, now=1001)

        updated, created = await payment_env.invite_service.ensure_invite(payment, now=2000)

        assert created is False
        assert updated == payment
    assert payment_env.bot.calls == []


async def test_send_invite_message_success_and_permanent_errors(payment_env) -> None:
    service: InviteService = payment_env.invite_service
    bot: FakeBot = payment_env.bot

    assert await service.send_invite_message(42, "https://t.me/+invite") is True
    sent = bot.calls_named("send_message")[0]
    assert sent["chat_id"] == 42
    assert sent["text"] == texts.PAYMENT_GRANTED_WITH_INVITE.format(invite_link="https://t.me/+invite")

    bot.send_error = _telegram_bad_request("chat not found")
    assert await service.send_invite_message(42, "https://t.me/+invite") is False

    bot.send_error = RuntimeError("network down")
    with pytest.raises(RuntimeError):
        await service.send_invite_message(42, "https://t.me/+invite")
