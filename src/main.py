"""Application entry point for AneePay Telegram bot polling."""

import asyncio

import structlog
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

from src.api.client import AneepayApiClient
from src.core.config import Settings
from src.core.db import Database
from src.core.logging import configure_logging
from src.handlers.user import router as user_router
from src.repository import Repository
from src.services.payments import PaymentService

logger = structlog.get_logger(__name__)


async def main() -> None:
    """Start bot polling and gracefully close resources on shutdown."""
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
    try:
        await database.connect()
        repository = Repository(database)
        payment_service = PaymentService(repository, api_client, settings)
        dispatcher["settings"] = settings
        dispatcher["payment_service"] = payment_service
        dispatcher.include_router(user_router)

        await bot.delete_webhook()
        logger.info("bot_started")
        await dispatcher.start_polling(
            bot,
            polling_timeout=settings.poll_timeout_seconds,
            handle_signals=True,
        )
    finally:
        logger.info("bot_stopped")
        await api_client.aclose()
        await bot.session.close()
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
