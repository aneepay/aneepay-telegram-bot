"""Webhook worker retry and recovery tests."""

from src.core.db import Database
from src.repository import PaymentStatus, Repository, WebhookEventStatus
from src.services.invites import InviteService
from src.services.revoke import RevokeService
from src.services.webhook_processor import WebhookProcessor, WebhookWorker
from tests.conftest import FakeBot, make_settings
from tests.webhook_fixtures import CONFIRMED_EVENT_ID, CONFIRMED_RAW, PAYMENT_ID


def _worker(env, **settings_overrides: object) -> tuple[WebhookWorker, FakeBot]:
    settings = make_settings(env.settings.db_path.parent, **settings_overrides)
    bot = FakeBot()
    invite_service = InviteService(env.repository, bot, settings)  # type: ignore[arg-type]
    revoke_service = RevokeService(env.repository, bot, settings)  # type: ignore[arg-type]
    processor = WebhookProcessor(env.repository, invite_service, revoke_service)
    return WebhookWorker(env.repository, processor, settings, poll_interval=0.01), bot


async def _prepare_confirmed_event(env) -> None:
    await env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    await env.repository.insert_webhook_event(
        CONFIRMED_EVENT_ID,
        "payment.confirmed",
        PAYMENT_ID,
        CONFIRMED_RAW.encode(),
        now=1000,
    )


async def test_worker_retries_transient_error_then_processes(payment_env) -> None:
    await _prepare_confirmed_event(payment_env)
    worker, bot = _worker(payment_env, event_retry_max=2, event_retry_backoff=0)
    bot.create_errors = [RuntimeError("telegram down")]

    first = await worker.process_pending_once()

    assert first == 1
    event = await payment_env.repository.get_webhook_event(CONFIRMED_EVENT_ID)
    assert event is not None
    assert event.status == WebhookEventStatus.RECEIVED
    assert event.attempts == 1
    assert "InviteError" in (event.last_error or "")
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.PAID

    second = await worker.process_pending_once()

    assert second == 1
    event = await payment_env.repository.get_webhook_event(CONFIRMED_EVENT_ID)
    assert event is not None
    assert event.status == WebhookEventStatus.PROCESSED
    assert event.attempts == 1
    assert event.processed_at is not None
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.GRANTED
    assert bot.call_names == ["create_chat_invite_link", "create_chat_invite_link", "send_message"]


async def test_worker_marks_failed_after_attempts_exhausted(payment_env) -> None:
    await _prepare_confirmed_event(payment_env)
    worker, bot = _worker(payment_env, event_retry_max=1, event_retry_backoff=0)
    bot.create_error = RuntimeError("telegram down")

    assert await worker.process_pending_once() == 1

    event = await payment_env.repository.get_webhook_event(CONFIRMED_EVENT_ID)
    assert event is not None
    assert event.status == WebhookEventStatus.FAILED
    assert event.attempts == 1
    assert event.processed_at is not None
    assert await payment_env.repository.get_pending_webhook_events(worker.max_attempts) == []
    assert await worker.process_pending_once() == 0


async def test_worker_uses_exponential_backoff(payment_env) -> None:
    await _prepare_confirmed_event(payment_env)
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    settings = make_settings(payment_env.settings.db_path.parent, event_retry_max=3, event_retry_backoff=1.5)
    bot = FakeBot()
    bot.create_errors = [RuntimeError("down")]
    invite_service = InviteService(payment_env.repository, bot, settings)  # type: ignore[arg-type]
    revoke_service = RevokeService(payment_env.repository, bot, settings)  # type: ignore[arg-type]
    processor = WebhookProcessor(payment_env.repository, invite_service, revoke_service)
    worker = WebhookWorker(payment_env.repository, processor, settings, sleep=fake_sleep, poll_interval=0.01)

    await worker.process_pending_once()

    assert delays == [1.5]


async def test_new_worker_recovers_received_and_failed_events_after_restart(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    await payment_env.repository.insert_webhook_event(
        CONFIRMED_EVENT_ID,
        "payment.confirmed",
        PAYMENT_ID,
        CONFIRMED_RAW.encode(),
        now=1000,
    )
    await payment_env.repository.record_webhook_event_failure(
        CONFIRMED_EVENT_ID,
        "previous crash",
        exhausted=False,
        now=1001,
    )

    restarted_db = Database(payment_env.settings.db_path)
    await restarted_db.connect()
    try:
        repo = Repository(restarted_db)
        settings = make_settings(payment_env.settings.db_path.parent, event_retry_max=3, event_retry_backoff=0)
        bot = FakeBot()
        invite_service = InviteService(repo, bot, settings)  # type: ignore[arg-type]
        revoke_service = RevokeService(repo, bot, settings)  # type: ignore[arg-type]
        processor = WebhookProcessor(repo, invite_service, revoke_service)
        worker = WebhookWorker(repo, processor, settings, poll_interval=0.01)

        assert await worker.process_pending_once() == 1

        event = await repo.get_webhook_event(CONFIRMED_EVENT_ID)
        assert event is not None
        assert event.status == WebhookEventStatus.PROCESSED
        assert event.attempts == 1
        payment = await repo.get_payment(PAYMENT_ID)
        assert payment is not None
        assert payment.status == PaymentStatus.GRANTED
    finally:
        await restarted_db.close()


async def test_worker_run_processes_pending_and_stops(payment_env) -> None:
    await _prepare_confirmed_event(payment_env)
    worker, _bot = _worker(payment_env, event_retry_max=1, event_retry_backoff=0)

    worker.wake()
    await worker.process_pending_once()
    worker.request_stop()
    assert await worker.process_pending_once() == 0

    event = await payment_env.repository.get_webhook_event(CONFIRMED_EVENT_ID)
    assert event is not None
    assert event.status == WebhookEventStatus.PROCESSED
