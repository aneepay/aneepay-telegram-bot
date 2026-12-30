"""Access revocation: channel ban/unban and status transitions."""

import time

import structlog
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

from src.core.config import Settings
from src.repository import Payment, PaymentStatus, Repository

logger = structlog.get_logger(__name__)

TERMINAL_STATUSES = (PaymentStatus.REVOKED, PaymentStatus.REFUNDED, PaymentStatus.EXPIRED)


def _timestamp(now: int | None) -> int:
    return int(time.time()) if now is None else now


class RevokeService:
    """Revokes channel access and updates the payment status."""

    def __init__(self, repository: Repository, bot: Bot, settings: Settings) -> None:
        """Store repository, Telegram bot and settings."""
        self._repository = repository
        self._bot = bot
        self._settings = settings

    async def _ban_and_unban(self, payment_id: str, telegram_user_id: int) -> None:
        try:
            await self._bot.ban_chat_member(
                chat_id=self._settings.channel_id,
                user_id=telegram_user_id,
            )
        except TelegramBadRequest as exc:
            logger.warning(
                "ban_chat_member_ignored",
                payment_id=payment_id,
                telegram_user_id=telegram_user_id,
                error_type=type(exc).__name__,
            )
        try:
            await self._bot.unban_chat_member(
                chat_id=self._settings.channel_id,
                user_id=telegram_user_id,
            )
        except TelegramBadRequest as exc:
            logger.warning(
                "unban_chat_member_ignored",
                payment_id=payment_id,
                telegram_user_id=telegram_user_id,
                error_type=type(exc).__name__,
            )

    async def _transition(
        self,
        payment_id: str,
        source_status: PaymentStatus,
        target: PaymentStatus,
        now: int,
    ) -> Payment | None:
        updated = await self._repository.transition_status(
            payment_id,
            (source_status,),
            target,
            now=now,
        )
        if updated is None:
            updated = await self._repository.get_payment(payment_id)
        return updated

    def _target_status(self, status: PaymentStatus, pending_status: PaymentStatus) -> PaymentStatus:
        if status == PaymentStatus.PENDING:
            return pending_status
        return PaymentStatus.REVOKED

    async def revoke(
        self,
        payment_id: str,
        *,
        pending_status: PaymentStatus = PaymentStatus.REVOKED,
        source: str = "manual",
        now: int | None = None,
    ) -> Payment | None:
        """Revoke access for a known payment.

        Granted payments are banned then unbanned before becoming revoked.
        Pending payments receive pending_status; paid payments become revoked.
        """
        timestamp = _timestamp(now)
        payment = await self._repository.get_payment(payment_id)
        if payment is None:
            logger.warning("revoke_payment_not_found", payment_id=payment_id, source=source)
            return None
        if payment.status in TERMINAL_STATUSES:
            logger.info("revoke_payment_noop", payment_id=payment_id, status=payment.status.value, source=source)
            return payment

        if payment.status == PaymentStatus.GRANTED:
            await self._ban_and_unban(payment_id, payment.telegram_user_id)
        target = self._target_status(payment.status, pending_status)
        updated = await self._transition(payment_id, payment.status, target, timestamp)
        logger.info(
            "payment_revoked",
            payment_id=payment_id,
            previous_status=payment.status.value,
            status=updated.status.value if updated is not None else None,
            source=source,
        )
        return updated
