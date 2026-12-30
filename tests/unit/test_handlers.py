"""Handler and payment flow tests with a fake API client and SQLite."""

from uuid import UUID

import pytest
from aiogram.filters import CommandObject

from src.api.client import (
    AneepayApiAuthError,
    AneepayApiUnavailableError,
    LinkNotFoundError,
    LinkUnavailableError,
    RateLimitedError,
)
from src.handlers import texts
from src.handlers.user import handle_start, handle_status, payment_url
from src.repository import PaymentStatus
from tests.conftest import DEFAULT_PAYMENT_ID, FakeMessage, make_link

SECOND_PAYMENT_ID = UUID("11111111-2222-3333-4444-555555555555")
FUTURE_EXPIRY = 4_102_444_800


def _start(msg: FakeMessage, env, slug: str | None = None) -> None:
    return handle_start(
        message=msg,
        command=CommandObject(command="start", args=slug),
        settings=env.settings,
        payment_service=env.service,
        invite_service=env.invite_service,
    )


def _status(msg: FakeMessage, env) -> None:
    return handle_status(
        message=msg,
        settings=env.settings,
        payment_service=env.service,
        invite_service=env.invite_service,
    )


def _button_url(msg: FakeMessage) -> str:
    markup = msg.last_markup
    assert markup is not None
    return markup.inline_keyboard[0][0].url


async def test_status_without_payments(payment_env) -> None:
    msg = FakeMessage()

    await _status(msg, payment_env)

    assert msg.last_text == texts.NO_PAYMENTS
    assert msg.last_markup is None


async def test_start_without_argument_shows_instruction(payment_env) -> None:
    msg = FakeMessage()

    await _start(msg, payment_env)

    assert msg.last_text == texts.START_INSTRUCTION
    assert msg.last_markup is None
    assert payment_env.api.calls == []


async def test_start_with_whitespace_argument_shows_instruction(payment_env) -> None:
    msg = FakeMessage()

    await _start(msg, payment_env, "   ")

    assert msg.last_text == texts.START_INSTRUCTION
    assert payment_env.api.calls == []


async def test_start_new_owned_link_prepares_and_saves_pending(payment_env) -> None:
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert payment_env.api.calls == [
        ("find_owned_link", "demo"),
        ("get_link", "demo"),
        ("prepare_link_payment", "demo"),
    ]
    payment = await payment_env.repository.get_payment(str(DEFAULT_PAYMENT_ID))
    assert payment is not None
    assert payment.status == PaymentStatus.PENDING
    assert payment.slug == "demo"
    assert payment.telegram_user_id == 42
    assert msg.last_text == texts.PAYMENT_PENDING
    assert _button_url(msg) == payment_url(payment_env.settings, str(DEFAULT_PAYMENT_ID))
    assert _button_url(msg) == f"https://pay.aneepay.test/pay/?payment_id={DEFAULT_PAYMENT_ID}"
    assert msg.last_markup.inline_keyboard[0][0].text == texts.PAY_BUTTON


async def test_repeat_start_pending_reuses_attempt_without_new_prepare(payment_env) -> None:
    first = FakeMessage(user_id=42)
    await _start(first, payment_env, "demo")
    calls_after_first = list(payment_env.api.calls)

    second = FakeMessage(user_id=42)
    await _start(second, payment_env, "demo")

    assert payment_env.api.calls == calls_after_first
    assert payment_env.api.calls.count(("prepare_link_payment", "demo")) == 1
    assert _button_url(second) == _button_url(first)
    latest = await payment_env.repository.get_latest_payment(42)
    assert latest is not None
    assert latest.payment_id == str(DEFAULT_PAYMENT_ID)


async def test_start_returns_existing_granted_invite_without_api_calls(payment_env) -> None:
    payment_id = str(DEFAULT_PAYMENT_ID)
    await payment_env.repository.create_payment(payment_id, "demo", 42, now=1000)
    await payment_env.repository.update_status(payment_id, PaymentStatus.GRANTED, now=1001)
    await payment_env.repository.set_invite(payment_id, "https://t.me/+invite", FUTURE_EXPIRY, now=1002)
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert payment_env.api.calls == []
    assert payment_env.bot.calls == []
    assert msg.last_text == texts.PAYMENT_GRANTED_WITH_INVITE.format(invite_link="https://t.me/+invite")


async def test_start_paid_payment_creates_and_sends_invite(payment_env) -> None:
    payment_id = str(DEFAULT_PAYMENT_ID)
    await payment_env.repository.create_payment(payment_id, "demo", 42, now=1000)
    await payment_env.repository.update_status(payment_id, PaymentStatus.PAID, now=1001)
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert payment_env.api.calls == []
    assert msg.last_text == texts.PAYMENT_GRANTED_WITH_INVITE.format(invite_link="https://t.me/+invite")
    payment = await payment_env.repository.get_payment(payment_id)
    assert payment is not None
    assert payment.status == PaymentStatus.GRANTED
    assert payment.invite_link == "https://t.me/+invite"
    assert payment_env.bot.call_names == ["create_chat_invite_link"]


async def test_start_reissues_expired_granted_invite(payment_env) -> None:
    payment_id = str(DEFAULT_PAYMENT_ID)
    await payment_env.repository.create_payment(payment_id, "demo", 42, now=1000)
    await payment_env.repository.update_status(payment_id, PaymentStatus.GRANTED, now=1001)
    await payment_env.repository.set_invite(payment_id, "https://t.me/+old", 5000, now=1002)
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert payment_env.bot.call_names == ["revoke_chat_invite_link", "create_chat_invite_link"]
    assert payment_env.bot.calls_named("revoke_chat_invite_link")[0]["invite_link"] == "https://t.me/+old"
    assert msg.last_text == texts.PAYMENT_GRANTED_WITH_INVITE.format(invite_link="https://t.me/+invite")
    payment = await payment_env.repository.get_payment(payment_id)
    assert payment is not None
    assert payment.status == PaymentStatus.GRANTED
    assert payment.invite_link == "https://t.me/+invite"


async def test_start_creates_new_attempt_after_terminal_status(payment_env) -> None:
    payment_id = str(DEFAULT_PAYMENT_ID)
    await payment_env.repository.create_payment(payment_id, "demo", 42, now=1000)
    await payment_env.repository.update_status(payment_id, PaymentStatus.EXPIRED, now=1001)
    payment_env.api.prepared_id = SECOND_PAYMENT_ID

    msg = FakeMessage(user_id=42)
    await _start(msg, payment_env, "demo")

    assert ("prepare_link_payment", "demo") in payment_env.api.calls
    new_payment = await payment_env.repository.get_payment(str(SECOND_PAYMENT_ID))
    assert new_payment is not None
    assert new_payment.status == PaymentStatus.PENDING
    old_payment = await payment_env.repository.get_payment(payment_id)
    assert old_payment is not None
    assert old_payment.status == PaymentStatus.EXPIRED
    assert _button_url(msg) == f"https://pay.aneepay.test/pay/?payment_id={SECOND_PAYMENT_ID}"


async def test_start_not_owned_does_not_prepare_or_save(payment_env) -> None:
    payment_env.api.owned_link = None
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert msg.last_text == texts.LINK_NOT_OWNED
    assert payment_env.api.calls == [("find_owned_link", "demo")]
    assert await payment_env.repository.get_latest_payment(42) is None


async def test_start_owned_but_inactive_link_does_not_prepare(payment_env) -> None:
    payment_env.api.owned_link = make_link("demo", status="expired")
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert msg.last_text == texts.LINK_UNAVAILABLE
    assert payment_env.api.calls == [("find_owned_link", "demo")]
    assert await payment_env.repository.get_latest_payment(42) is None


async def test_start_link_expired_on_public_get(payment_env) -> None:
    payment_env.api.link_error = LinkUnavailableError("link_expired", status_code=410)
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert msg.last_text == texts.LINK_UNAVAILABLE
    assert payment_env.api.calls == [("find_owned_link", "demo"), ("get_link", "demo")]
    assert await payment_env.repository.get_latest_payment(42) is None


async def test_start_link_not_found_on_public_get(payment_env) -> None:
    payment_env.api.link_error = LinkNotFoundError("link_not_found", status_code=404)
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert msg.last_text == texts.LINK_NOT_FOUND
    assert ("prepare_link_payment", "demo") not in payment_env.api.calls
    assert await payment_env.repository.get_latest_payment(42) is None


async def test_start_link_status_not_active_on_public_get(payment_env) -> None:
    payment_env.api.link = make_link("demo", status="closed")
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert msg.last_text == texts.LINK_UNAVAILABLE
    assert ("prepare_link_payment", "demo") not in payment_env.api.calls
    assert await payment_env.repository.get_latest_payment(42) is None


async def test_start_prepare_rate_limited(payment_env) -> None:
    payment_env.api.prepare_error = RateLimitedError("too many", status_code=429)
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert msg.last_text == texts.RATE_LIMITED
    assert payment_env.api.calls.count(("prepare_link_payment", "demo")) == 1
    assert await payment_env.repository.get_latest_payment(42) is None


async def test_start_prepare_unavailable(payment_env) -> None:
    payment_env.api.prepare_error = AneepayApiUnavailableError("down", status_code=503)
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert msg.last_text == texts.API_UNAVAILABLE
    assert await payment_env.repository.get_latest_payment(42) is None


async def test_start_ownership_auth_error_is_generic(payment_env) -> None:
    payment_env.api.owned_error = AneepayApiAuthError("bad key", status_code=401)
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert msg.last_text == texts.API_UNAVAILABLE
    assert payment_env.api.calls == [("find_owned_link", "demo")]
    assert await payment_env.repository.get_latest_payment(42) is None


async def test_start_ownership_unavailable_is_generic(payment_env) -> None:
    payment_env.api.owned_error = AneepayApiUnavailableError("down")
    msg = FakeMessage(user_id=42)

    await _start(msg, payment_env, "demo")

    assert msg.last_text == texts.API_UNAVAILABLE
    assert payment_env.api.calls == [("find_owned_link", "demo")]


async def test_status_pending_shows_payment_button(payment_env) -> None:
    await payment_env.repository.create_payment(str(DEFAULT_PAYMENT_ID), "demo", 42, now=1000)
    msg = FakeMessage(user_id=42)

    await _status(msg, payment_env)

    assert msg.last_text == texts.PAYMENT_PENDING
    assert _button_url(msg) == f"https://pay.aneepay.test/pay/?payment_id={DEFAULT_PAYMENT_ID}"


async def test_status_granted_with_invite(payment_env) -> None:
    payment_id = str(DEFAULT_PAYMENT_ID)
    await payment_env.repository.create_payment(payment_id, "demo", 42, now=1000)
    await payment_env.repository.update_status(payment_id, PaymentStatus.GRANTED, now=1001)
    await payment_env.repository.set_invite(payment_id, "https://t.me/+invite", FUTURE_EXPIRY, now=1002)
    msg = FakeMessage(user_id=42)

    await _status(msg, payment_env)

    assert msg.last_text == texts.PAYMENT_GRANTED_WITH_INVITE.format(invite_link="https://t.me/+invite")
    assert payment_env.bot.calls == []


async def test_status_granted_without_invite_creates_invite(payment_env) -> None:
    payment_id = str(DEFAULT_PAYMENT_ID)
    await payment_env.repository.create_payment(payment_id, "demo", 42, now=1000)
    await payment_env.repository.update_status(payment_id, PaymentStatus.GRANTED, now=1001)
    msg = FakeMessage(user_id=42)

    await _status(msg, payment_env)

    assert msg.last_text == texts.PAYMENT_GRANTED_WITH_INVITE.format(invite_link="https://t.me/+invite")


async def test_status_paid_creates_invite(payment_env) -> None:
    payment_id = str(DEFAULT_PAYMENT_ID)
    await payment_env.repository.create_payment(payment_id, "demo", 42, now=1000)
    await payment_env.repository.update_status(payment_id, PaymentStatus.PAID, now=1001)
    msg = FakeMessage(user_id=42)

    await _status(msg, payment_env)

    assert msg.last_text == texts.PAYMENT_GRANTED_WITH_INVITE.format(invite_link="https://t.me/+invite")


async def test_status_invite_creation_failure_shows_error(payment_env) -> None:
    payment_id = str(DEFAULT_PAYMENT_ID)
    await payment_env.repository.create_payment(payment_id, "demo", 42, now=1000)
    await payment_env.repository.update_status(payment_id, PaymentStatus.PAID, now=1001)
    payment_env.bot.create_error = RuntimeError("telegram down")
    msg = FakeMessage(user_id=42)

    await _status(msg, payment_env)

    assert msg.last_text == texts.INVITE_FAILED
    payment = await payment_env.repository.get_payment(payment_id)
    assert payment is not None
    assert payment.status == PaymentStatus.PAID


@pytest.mark.parametrize(
    ("status", "expected_text"),
    [
        (PaymentStatus.REVOKED, texts.PAYMENT_REVOKED),
        (PaymentStatus.REFUNDED, texts.PAYMENT_REFUNDED),
        (PaymentStatus.EXPIRED, texts.PAYMENT_EXPIRED),
    ],
)
async def test_status_terminal_states(payment_env, status: PaymentStatus, expected_text: str) -> None:
    payment_id = str(DEFAULT_PAYMENT_ID)
    await payment_env.repository.create_payment(payment_id, "demo", 42, now=1000)
    await payment_env.repository.update_status(payment_id, status, now=1001)
    msg = FakeMessage(user_id=42)

    await _status(msg, payment_env)

    assert msg.last_text == expected_text
