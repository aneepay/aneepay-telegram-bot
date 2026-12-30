"""Application entry point for AneePay Telegram bot polling and webhooks."""

import asyncio
from contextlib import suppress

import structlog
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiohttp import web

from src.api.client import AneepayApiClient
from src.core.config import Settings
from src.core.db import Database
from src.core.health import HealthState
from src.core.logging import configure_logging
from src.handlers.user import router as user_router
from src.repository import Repository
from src.services.invites import InviteService
from src.services.payments import PaymentService
from src.services.revoke import RevokeService
from src.services.webhook_processor import WebhookProcessor, WebhookWorker
from src.webhook.server import create_webhook_app

logger = structlog.get_logger(__name__)


async def main() -> None:
    """Start polling, webhook HTTP server and worker, then shut down cleanly."""
    settings = Settings()
    configure_logging(settings.log_level, debug=settings.log_level == "DEBUG")

    database = Database(settings.db_path)
    api_client = AneepayApiClient(
        base_url=settings.aneepay_api_base_url,
        api_key=settings.aneepay_api_key,
        timeout=settings.http_timeout_seconds,
        retry_backoff=settings.event_retry_backoff,
    )
    bot = Bot(
        token=settings.bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=None),
    )
    dispatcher = Dispatcher()
    health_state = HealthState(polling=False)
    worker: WebhookWorker | None = None
    worker_task: asyncio.Task[None] | None = None
    runner: web.AppRunner | None = None
    try:
        await database.connect()
        repository = Repository(database)
        payment_service = PaymentService(repository, api_client, settings)
        invite_service = InviteService(repository, bot, settings)
        revoke_service = RevokeService(repository, bot, settings)
        processor = WebhookProcessor(repository, invite_service, revoke_service)
        worker = WebhookWorker(repository, processor, settings)

        app = create_webhook_app(
            settings,
            repository,
            health_state=health_state,
            on_event=worker.wake,
        )
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, host="0.0.0.0", port=settings.port)  # noqa: S104
        await site.start()

        worker_task = asyncio.create_task(worker.run())
        dispatcher["settings"] = settings
        dispatcher["payment_service"] = payment_service
        dispatcher["invite_service"] = invite_service
        dispatcher.include_router(user_router)

        await bot.delete_webhook()
        health_state.polling = True
        logger.info("bot_started", port=settings.port)
        await dispatcher.start_polling(
            bot,
            polling_timeout=settings.poll_timeout_seconds,
            handle_signals=True,
        )
    finally:
        health_state.polling = False
        if worker is not None:
            worker.request_stop()
        if worker_task is not None:
            worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await worker_task
        if runner is not None:
            await runner.cleanup()
        logger.info("bot_stopped")
        await api_client.aclose()
        await bot.session.close()
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
