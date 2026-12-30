"""Container CLI for manual access revocation."""

import argparse
import asyncio
from collections.abc import Sequence

from aiogram import Bot

from src.core.config import Settings
from src.core.db import Database
from src.core.logging import configure_logging
from src.repository import Repository
from src.services.revoke import RevokeService


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(prog="aneepay-telegram-bot")
    subparsers = parser.add_subparsers(dest="command", required=True)
    revoke = subparsers.add_parser("revoke", help="Revoke access for a payment")
    revoke.add_argument("payment_id", help="AneePay payment UUID")
    return parser


async def run_revoke(
    payment_id: str,
    revoke_service: RevokeService,
) -> tuple[int, str]:
    """Revoke a payment and return an exit code with a printable message."""
    payment = await revoke_service.revoke(payment_id, source="cli")
    if payment is None:
        return 1, f"Payment {payment_id} not found"
    return 0, f"Payment {payment_id} status: {payment.status.value}"


async def _async_main(args: argparse.Namespace, settings: Settings) -> int:
    database = Database(settings.db_path)
    bot = Bot(token=settings.bot_token.get_secret_value())
    try:
        await database.connect()
        repository = Repository(database)
        revoke_service = RevokeService(repository, bot, settings)
        code, message = await run_revoke(args.payment_id, revoke_service)
        print(message)  # noqa: T201
        return code
    finally:
        await bot.session.close()
        await database.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, configure runtime and execute the requested command."""
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings()
    configure_logging(settings.log_level, debug=settings.log_level == "DEBUG")
    return asyncio.run(_async_main(args, settings))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
