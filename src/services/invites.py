"""Telegram invite creation, reissue and delivery."""

import time

import structlog
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from src.core.config import Settings
from src.handlers import texts
from src.repository import Payment, PaymentStatus, Repository

logger = structlog.get_logger(__name__)

INVITE_NAME_MAX_LENGTH = 32


class InviteError(RuntimeError):
    """Invite creation or persistence failed."""


def _timestamp(now: int | None) -> int:
    return int(time.time()) if now is None else now


class InviteService:
    """Creates, reissues and revokes channel invite links."""

    def __init__(self, repository: Repository, bot: Bot, settings: Settings) -> None:
        """Store repository, Telegram bot and settings."""
        self._repository = repository
        self._bot = bot
        self._settings = settings

    async def create_invite(self, payment_id: str, *, now: int | None = None) -> tuple[str, int]:
        """Create a single-use channel invite and return its link and expiry."""
        timestamp = _timestamp(now)
        expires_at = timestamp + self._settings.invite_ttl_hours * 3600
        name = f"aneepay-{payment_id}"[:INVITE_NAME_MAX_LENGTH]
        try:
            invite = await self._bot.create_chat_invite_link(
                chat_id=self._settings.channel_id,
                member_limit=1,
                expire_date=expires_at,
                name=name,
            )
        except Exception as exc:
            raise InviteError("Failed to create channel invite link") from exc
        link = getattr(invite, "invite_link", None)
        if not link:
            raise InviteError("Telegram returned an empty invite link")
        logger.info("invite_created", payment_id=payment_id, invite_expires_at=expires_at)
        return str(link), expires_at

    async def revoke_invite(self, invite_link: str, *, payment_id: str | None = None) -> None:
        """Best-effort revoke of an old invite link."""
        try:
            await self._bot.revoke_chat_invite_link(
                chat_id=self._settings.channel_id,
                invite_link=invite_link,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "invite_revoke_failed",
                payment_id=payment_id,
                error_type=type(exc).__name__,
            )
            return
        logger.info("invite_revoked", payment_id=payment_id)

    async def _grant_paid_payment(self, payment: Payment, timestamp: int) -> tuple[Payment, bool]:
        link, expires_at = await self.create_invite(payment.payment_id, now=timestamp)
        updated = await self._repository.grant_with_invite(
            payment.payment_id,
            link,
            expires_at,
            now=timestamp,
        )
        if updated is None:
            await self.revoke_invite(link, payment_id=payment.payment_id)
            current = await self._repository.get_payment(payment.payment_id)
            if current is None:
                raise InviteError("Payment disappeared while granting access")
            return current, False
        return updated, True

    async def _reissue_granted_invite(self, payment: Payment, timestamp: int) -> tuple[Payment, bool]:
        if payment.invite_link:
            await self.revoke_invite(payment.invite_link, payment_id=payment.payment_id)
        link, expires_at = await self.create_invite(payment.payment_id, now=timestamp)
        updated = await self._repository.set_invite(
            payment.payment_id,
            link,
            expires_at,
            now=timestamp,
        )
        if updated is None:
            await self.revoke_invite(link, payment_id=payment.payment_id)
            raise InviteError("Payment disappeared while reissuing invite")
        return updated, True

    async def ensure_invite(self, payment: Payment, *, now: int | None = None) -> tuple[Payment, bool]:
        """Ensure a paid/granted payment has a valid invite link.

        Returns the updated payment and whether a new invite was issued.
        """
        timestamp = _timestamp(now)
        if payment.status == PaymentStatus.PAID:
            return await self._grant_paid_payment(payment, timestamp)
        if payment.status != PaymentStatus.GRANTED:
            return payment, False
        has_active_invite = bool(payment.invite_link) and (
            payment.invite_expires_at is None or payment.invite_expires_at > timestamp
        )
        if has_active_invite:
            return payment, False
        return await self._reissue_granted_invite(payment, timestamp)

    async def send_invite_message(self, telegram_user_id: int, invite_link: str) -> bool:
        """Send the invite link to the buyer; return False for permanent Telegram errors."""
        try:
            await self._bot.send_message(
                chat_id=telegram_user_id,
                text=texts.PAYMENT_GRANTED_WITH_INVITE.format(invite_link=invite_link),
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning(
                "invite_message_failed",
                telegram_user_id=telegram_user_id,
                error_type=type(exc).__name__,
            )
            return False
        except Exception as exc:
            logger.warning(
                "invite_message_transient_failure",
                telegram_user_id=telegram_user_id,
                error_type=type(exc).__name__,
            )
            raise
        return True
