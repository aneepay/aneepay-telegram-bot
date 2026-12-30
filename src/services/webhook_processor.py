"""Background worker and event transitions for stored webhooks."""

import asyncio
import time
from collections.abc import Awaitable, Callable

import structlog

from src.core.config import Settings
from src.repository import Payment, PaymentStatus, Repository, WebhookEvent, WebhookEventStatus
from src.services.invites import InviteService
from src.services.revoke import RevokeService
from src.webhook.schemas import EventKind, ParsedWebhookEvent, WebhookPayloadError, parse_webhook_payload

logger = structlog.get_logger(__name__)


class WebhookProcessor:
    """Applies a parsed webhook event to the payment state machine."""

    def __init__(
        self,
        repository: Repository,
        invite_service: InviteService,
        revoke_service: RevokeService,
    ) -> None:
        """Store repository and domain services."""
        self._repository = repository
        self._invite_service = invite_service
        self._revoke_service = revoke_service

    async def process_event(self, event: WebhookEvent, *, now: int | None = None) -> WebhookEventStatus:
        """Process one event, returning processed, ignored or raising for retry."""
        timestamp = int(time.time()) if now is None else now
        try:
            parsed = parse_webhook_payload(event.raw_body)
        except WebhookPayloadError:
            logger.warning("webhook_payload_unparseable", event_id=event.event_id)
            return WebhookEventStatus.IGNORED

        payment = await self._repository.get_payment(parsed.payment_id)
        if payment is None:
            logger.warning(
                "webhook_unknown_payment",
                event_id=event.event_id,
                payment_id=parsed.payment_id,
                event_type=parsed.event_type,
            )
            return WebhookEventStatus.IGNORED

        if parsed.kind == EventKind.PAYMENT_CONFIRMED:
            return await self._handle_confirmed(event.event_id, payment, timestamp)
        if parsed.kind == EventKind.PAYMENT_REFUNDED:
            return await self._handle_refunded(event.event_id, parsed, payment, timestamp)
        return await self._handle_subscription_cancelled(event.event_id, payment, timestamp)

    async def _handle_confirmed(
        self,
        event_id: str,
        payment: Payment,
        now: int,
    ) -> WebhookEventStatus:
        if payment.status in (PaymentStatus.REVOKED, PaymentStatus.REFUNDED, PaymentStatus.EXPIRED):
            logger.info(
                "webhook_late_confirmation_ignored",
                event_id=event_id,
                payment_id=payment.payment_id,
                status=payment.status.value,
            )
            return WebhookEventStatus.IGNORED

        if payment.status == PaymentStatus.PENDING:
            transitioned = await self._repository.transition_status(
                payment.payment_id,
                (PaymentStatus.PENDING,),
                PaymentStatus.PAID,
                now=now,
            )
            if transitioned is None:
                current = await self._repository.get_payment(payment.payment_id)
                if current is None or current.status not in (PaymentStatus.PAID, PaymentStatus.GRANTED):
                    return WebhookEventStatus.IGNORED
                payment = current
            else:
                payment = transitioned

        if payment.status not in (PaymentStatus.PAID, PaymentStatus.GRANTED):
            return WebhookEventStatus.IGNORED

        updated, _created = await self._invite_service.ensure_invite(payment, now=now)
        if updated.status != PaymentStatus.GRANTED or not updated.invite_link:
            return WebhookEventStatus.IGNORED
        await self._invite_service.send_invite_message(updated.telegram_user_id, updated.invite_link)
        logger.info(
            "webhook_payment_granted",
            event_id=event_id,
            payment_id=updated.payment_id,
            telegram_user_id=updated.telegram_user_id,
        )
        return WebhookEventStatus.PROCESSED

    async def _handle_refunded(
        self,
        event_id: str,
        parsed: ParsedWebhookEvent,
        payment: Payment,
        now: int,
    ) -> WebhookEventStatus:
        if not parsed.is_full:
            logger.info(
                "webhook_partial_refund_ignored",
                event_id=event_id,
                payment_id=payment.payment_id,
                status=payment.status.value,
            )
            return WebhookEventStatus.PROCESSED
        await self._revoke_service.revoke(
            payment.payment_id,
            pending_status=PaymentStatus.REFUNDED,
            source="payment.refunded",
            now=now,
        )
        return WebhookEventStatus.PROCESSED

    async def _handle_subscription_cancelled(
        self,
        event_id: str,
        payment: Payment,
        now: int,
    ) -> WebhookEventStatus:
        await self._revoke_service.revoke(
            payment.payment_id,
            pending_status=PaymentStatus.REVOKED,
            source="subscription.cancelled",
            now=now,
        )
        logger.info(
            "webhook_subscription_cancelled",
            event_id=event_id,
            payment_id=payment.payment_id,
        )
        return WebhookEventStatus.PROCESSED


class WebhookWorker:
    """Polls stored webhook events and applies retry with exponential backoff."""

    def __init__(  # noqa: PLR0913
        self,
        repository: Repository,
        processor: WebhookProcessor,
        settings: Settings,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        poll_interval: float = 0.5,
    ) -> None:
        """Store dependencies and configure retry limits."""
        self._repository = repository
        self._processor = processor
        self._settings = settings
        self._clock = clock
        self._sleep = sleep
        self._poll_interval = poll_interval
        self._max_attempts = max(1, settings.event_retry_max)
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()

    @property
    def max_attempts(self) -> int:
        """Return the total number of processing attempts per event."""
        return self._max_attempts

    def wake(self) -> None:
        """Signal that a new event was stored."""
        self._wake.set()

    def request_stop(self) -> None:
        """Ask the worker loop to stop."""
        self._stop.set()
        self._wake.set()

    def _now(self) -> int:
        return int(self._clock())

    async def process_pending_once(self) -> int:
        """Process currently pending events once and return how many were handled."""
        events = await self._repository.get_pending_webhook_events(self._max_attempts)
        handled = 0
        for event in events:
            if self._stop.is_set():
                break
            await self._process_event_with_retry(event)
            handled += 1
        return handled

    async def _process_event_with_retry(self, event: WebhookEvent) -> None:
        try:
            outcome = await self._processor.process_event(event, now=self._now())
        except Exception as exc:  # noqa: BLE001
            attempts = event.attempts + 1
            exhausted = attempts >= self._max_attempts
            error = f"{type(exc).__name__}: {exc}"
            await self._repository.record_webhook_event_failure(
                event.event_id,
                error,
                exhausted=exhausted,
                now=self._now(),
            )
            if exhausted:
                logger.warning(
                    "webhook_event_failed",
                    event_id=event.event_id,
                    attempts=attempts,
                    error_type=type(exc).__name__,
                )
                return
            logger.warning(
                "webhook_event_retry_scheduled",
                event_id=event.event_id,
                attempts=attempts,
                max_attempts=self._max_attempts,
                error_type=type(exc).__name__,
            )
            delay = self._settings.event_retry_backoff * (2 ** (attempts - 1))
            if delay > 0:
                await self._sleep(delay)
            return

        await self._repository.mark_webhook_event_processed(
            event.event_id,
            outcome,
            now=self._now(),
        )
        logger.info(
            "webhook_event_handled",
            event_id=event.event_id,
            status=outcome.value,
        )

    async def run(self) -> None:
        """Process events until requested to stop, recovering pending rows on start."""
        logger.info("webhook_worker_started", max_attempts=self._max_attempts)
        try:
            while not self._stop.is_set():
                handled = await self.process_pending_once()
                if handled > 0:
                    continue
                self._wake.clear()
                if self._stop.is_set():
                    break
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=self._poll_interval)
                except TimeoutError:
                    continue
        finally:
            logger.info("webhook_worker_stopped")
