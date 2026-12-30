"""Telegram handlers for user commands."""

from urllib.parse import quote

import structlog
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from src.api.client import (
    AneepayApiAuthError,
    AneepayApiError,
    AneepayApiUnavailableError,
    LinkNotFoundError,
    LinkUnavailableError,
    RateLimitedError,
)
from src.core.config import Settings
from src.handlers import texts
from src.repository import Payment, PaymentStatus
from src.services.invites import InviteError, InviteService
from src.services.payments import LinkInactiveError, LinkNotOwnedError, PaymentService, PaymentServiceError

router = Router(name="user")
logger = structlog.get_logger(__name__)

_ERROR_TEXTS: dict[type[Exception], str] = {
    LinkNotOwnedError: texts.LINK_NOT_OWNED,
    LinkNotFoundError: texts.LINK_NOT_FOUND,
    LinkInactiveError: texts.LINK_UNAVAILABLE,
    LinkUnavailableError: texts.LINK_UNAVAILABLE,
    RateLimitedError: texts.RATE_LIMITED,
    AneepayApiAuthError: texts.API_UNAVAILABLE,
    AneepayApiUnavailableError: texts.API_UNAVAILABLE,
    AneepayApiError: texts.INVALID_REQUEST,
}


def _user_id(message: Message) -> int | None:
    if message.from_user is None:
        return None
    return message.from_user.id


def payment_url(settings: Settings, payment_id: str) -> str:
    """Build the hosted checkout URL for a payment."""
    return f"{settings.checkout_base_url}/pay/?payment_id={quote(payment_id, safe='')}"


def _payment_keyboard(settings: Settings, payment_id: str) -> InlineKeyboardMarkup:
    button = InlineKeyboardButton(text=texts.PAY_BUTTON, url=payment_url(settings, payment_id))
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


def _granted_text(invite_link: str | None) -> str:
    if invite_link:
        return texts.PAYMENT_GRANTED_WITH_INVITE.format(invite_link=invite_link)
    return texts.PAYMENT_GRANTED_NO_INVITE


async def _ensure_invite_for_message(
    message: Message,
    payment: Payment,
    invite_service: InviteService | None,
) -> Payment | None:
    if invite_service is None or payment.status not in (PaymentStatus.PAID, PaymentStatus.GRANTED):
        return payment
    try:
        updated, _created = await invite_service.ensure_invite(payment)
    except InviteError as exc:
        logger.warning(
            "invite_ensure_failed",
            payment_id=payment.payment_id,
            error_type=type(exc).__name__,
        )
        await message.answer(texts.INVITE_FAILED)
        return None
    return updated


async def _send_payment_state(
    message: Message,
    settings: Settings,
    payment: Payment,
    invite_service: InviteService | None = None,
) -> None:
    if payment.status == PaymentStatus.PENDING:
        await message.answer(
            texts.PAYMENT_PENDING,
            reply_markup=_payment_keyboard(settings, payment.payment_id),
        )
        return
    payment = await _ensure_invite_for_message(message, payment, invite_service)
    if payment is None:
        return
    if payment.status == PaymentStatus.PAID:
        await message.answer(texts.PAYMENT_PAID)
        return
    if payment.status == PaymentStatus.GRANTED:
        await message.answer(_granted_text(payment.invite_link))
        return
    if payment.status == PaymentStatus.REVOKED:
        await message.answer(texts.PAYMENT_REVOKED)
        return
    if payment.status == PaymentStatus.REFUNDED:
        await message.answer(texts.PAYMENT_REFUNDED)
        return
    await message.answer(texts.PAYMENT_EXPIRED)


async def _answer_payment_error(message: Message, exc: Exception) -> None:
    if isinstance(exc, AneepayApiAuthError):
        logger.error("aneepay_auth_error", status_code=exc.status_code)
    else:
        logger.warning("payment_request_failed", error_type=type(exc).__name__)
    await message.answer(_ERROR_TEXTS.get(type(exc), texts.INVALID_REQUEST))


@router.message(Command("start"))
async def handle_start(
    message: Message,
    command: CommandObject,
    settings: Settings,
    payment_service: PaymentService,
    invite_service: InviteService | None = None,
) -> None:
    """Handle /start and /start <slug>."""
    raw_args = (command.args or "").strip()
    if not raw_args:
        await message.answer(texts.START_INSTRUCTION)
        return
    slug = raw_args.split(maxsplit=1)[0]
    user_id = _user_id(message)
    if user_id is None:
        return
    try:
        payment = await payment_service.start_payment(slug, user_id)
    except (PaymentServiceError, AneepayApiError) as exc:
        await _answer_payment_error(message, exc)
        return
    await _send_payment_state(message, settings, payment, invite_service)


@router.message(Command("status"))
async def handle_status(
    message: Message,
    settings: Settings,
    payment_service: PaymentService,
    invite_service: InviteService | None = None,
) -> None:
    """Handle /status for the user's latest payment attempt."""
    user_id = _user_id(message)
    if user_id is None:
        return
    payment = await payment_service.get_latest_payment(user_id)
    if payment is None:
        await message.answer(texts.NO_PAYMENTS)
        return
    await _send_payment_state(message, settings, payment, invite_service)
