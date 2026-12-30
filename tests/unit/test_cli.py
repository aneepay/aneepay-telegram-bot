"""CLI revoke command tests."""

import pytest

from src.cli import build_parser, run_revoke
from src.repository import PaymentStatus
from tests.webhook_fixtures import PAYMENT_ID


def test_parser_accepts_revoke_command() -> None:
    args = build_parser().parse_args(["revoke", PAYMENT_ID])

    assert args.command == "revoke"
    assert args.payment_id == PAYMENT_ID


@pytest.mark.parametrize("argv", [[], ["unknown"], ["revoke"]])
def test_parser_rejects_invalid_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(argv)


async def test_run_revoke_marks_granted_payment_revoked(payment_env) -> None:
    await payment_env.repository.create_payment(PAYMENT_ID, "demo", 42, now=1000)
    await payment_env.repository.update_status(PAYMENT_ID, PaymentStatus.GRANTED, now=1001)

    code, message = await run_revoke(PAYMENT_ID, payment_env.revoke_service)

    assert code == 0
    assert message == f"Payment {PAYMENT_ID} status: revoked"
    payment = await payment_env.repository.get_payment(PAYMENT_ID)
    assert payment is not None
    assert payment.status == PaymentStatus.REVOKED
    assert payment_env.bot.call_names == ["ban_chat_member", "unban_chat_member"]


async def test_run_revoke_missing_payment_returns_nonzero(payment_env) -> None:
    code, message = await run_revoke("missing", payment_env.revoke_service)

    assert code == 1
    assert "not found" in message
