"""Repository and migration tests."""

import aiosqlite
import pytest

from src.core.db import Database
from src.repository import ActivePaymentExistsError, PaymentStatus, Repository

_INSERT_PAYMENT_SQL = """
    INSERT INTO payments (
        payment_id, slug, telegram_user_id, invite_link, invite_expires_at,
        status, created_at, updated_at
    ) VALUES (?, ?, ?, NULL, NULL, ?, ?, ?)
"""


async def _insert_payment(database: Database, status: str) -> None:
    async with database.transaction() as connection:
        await connection.execute(_INSERT_PAYMENT_SQL, ("pay-1", "demo", 42, status, 100, 100))


async def _failing_transaction(database: Database) -> None:
    async with database.transaction() as connection:
        await connection.execute(_INSERT_PAYMENT_SQL, ("pay-1", "demo", 42, "pending", 1000, 1000))
        raise RuntimeError("boom")


async def test_migrations_create_tables_and_set_version(database: Database) -> None:
    async with database.read() as connection:
        cursor = await connection.execute("PRAGMA user_version")
        version_row = await cursor.fetchone()
        await cursor.close()
        cursor = await connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        tables = {row["name"] for row in await cursor.fetchall()}
        await cursor.close()
        cursor = await connection.execute("PRAGMA journal_mode")
        journal_row = await cursor.fetchone()
        await cursor.close()
        cursor = await connection.execute("PRAGMA busy_timeout")
        busy_row = await cursor.fetchone()
        await cursor.close()

    assert version_row is not None
    assert version_row[0] == 1
    assert {"payments", "webhook_events"} <= tables
    assert journal_row is not None
    assert journal_row[0].lower() == "wal"
    assert busy_row is not None
    assert busy_row[0] == 5000


async def test_migrations_are_idempotent(database: Database, tmp_path) -> None:
    second = Database(tmp_path / "bot.db")
    await second.connect()
    try:
        async with second.read() as connection:
            cursor = await connection.execute("PRAGMA user_version")
            row = await cursor.fetchone()
            await cursor.close()
        assert row is not None
        assert row[0] == 1
    finally:
        await second.close()


async def test_create_and_get_payment(database: Database) -> None:
    repository = Repository(database)

    created = await repository.create_payment("pay-1", "demo", 42, now=1000)

    assert created.payment_id == "pay-1"
    assert created.slug == "demo"
    assert created.telegram_user_id == 42
    assert created.status == PaymentStatus.PENDING
    assert created.invite_link is None
    assert created.invite_expires_at is None
    assert created.created_at == 1000
    assert created.updated_at == 1000
    assert await repository.get_payment("pay-1") == created
    assert await repository.get_payment("missing") is None


async def test_unique_active_attempt_per_slug_and_user(database: Database) -> None:
    repository = Repository(database)
    await repository.create_payment("pay-1", "demo", 42, now=1000)

    with pytest.raises(ActivePaymentExistsError):
        await repository.create_payment("pay-2", "demo", 42, now=1001)

    await repository.create_payment("pay-3", "demo", 43, now=1002)
    await repository.create_payment("pay-4", "other", 42, now=1003)


async def test_new_attempt_allowed_after_terminal_status(database: Database) -> None:
    repository = Repository(database)
    await repository.create_payment("pay-1", "demo", 42, now=1000)
    await repository.update_status("pay-1", PaymentStatus.EXPIRED, now=1001)

    payment = await repository.create_payment("pay-2", "demo", 42, now=1002)

    assert payment.payment_id == "pay-2"
    assert await repository.get_active_attempt("demo", 42) == payment


async def test_create_attempt_or_get_active_returns_existing(database: Database) -> None:
    repository = Repository(database)
    first, created = await repository.create_attempt_or_get_active("pay-1", "demo", 42, now=1000)
    assert created is True

    second, created_again = await repository.create_attempt_or_get_active("pay-2", "demo", 42, now=1001)

    assert created_again is False
    assert second == first
    assert await repository.get_payment("pay-2") is None


async def test_create_attempt_or_get_active_creates_after_terminal(database: Database) -> None:
    repository = Repository(database)
    await repository.create_attempt_or_get_active("pay-1", "demo", 42, now=1000)
    await repository.update_status("pay-1", PaymentStatus.REVOKED, now=1001)

    payment, created = await repository.create_attempt_or_get_active("pay-2", "demo", 42, now=1002)

    assert created is True
    assert payment.payment_id == "pay-2"
    assert payment.status == PaymentStatus.PENDING


async def test_get_latest_payment_prefers_active_over_newer_terminal(database: Database) -> None:
    repository = Repository(database)
    await repository.create_payment("active", "demo", 42, now=1000)
    await repository.create_payment("old", "old", 42, now=2000)
    await repository.update_status("old", PaymentStatus.EXPIRED, now=3000)

    latest = await repository.get_latest_payment(42)

    assert latest is not None
    assert latest.payment_id == "active"


async def test_get_latest_payment_returns_newest_terminal_without_active(database: Database) -> None:
    repository = Repository(database)
    await repository.create_payment("older", "demo", 42, now=1000)
    await repository.update_status("older", PaymentStatus.REFUNDED, now=1000)
    await repository.create_payment("newer", "other", 42, now=2000)
    await repository.update_status("newer", PaymentStatus.REVOKED, now=2000)

    latest = await repository.get_latest_payment(42)

    assert latest is not None
    assert latest.payment_id == "newer"
    assert await repository.get_latest_payment(99) is None


async def test_update_status_and_set_invite(database: Database) -> None:
    repository = Repository(database)
    await repository.create_payment("pay-1", "demo", 42, now=1000)

    updated = await repository.update_status("pay-1", PaymentStatus.GRANTED, now=1100)
    assert updated is not None
    assert updated.status == PaymentStatus.GRANTED
    assert updated.updated_at == 1100

    with_invite = await repository.set_invite("pay-1", "https://t.me/+abc", 5000, now=1200)
    assert with_invite is not None
    assert with_invite.invite_link == "https://t.me/+abc"
    assert with_invite.invite_expires_at == 5000
    assert with_invite.updated_at == 1200

    cleared = await repository.set_invite("pay-1", None, None, now=1300)
    assert cleared is not None
    assert cleared.invite_link is None
    assert cleared.invite_expires_at is None
    assert await repository.update_status("missing", PaymentStatus.PAID) is None
    assert await repository.set_invite("missing", "x", 1) is None


async def test_transaction_rolls_back_on_error(database: Database) -> None:
    repository = Repository(database)

    with pytest.raises(RuntimeError):
        await _failing_transaction(database)

    assert await repository.get_payment("pay-1") is None


async def test_payment_status_check_constraint(database: Database) -> None:
    with pytest.raises(aiosqlite.IntegrityError):
        await _insert_payment(database, "unknown")


async def test_webhook_events_table_accepts_event(database: Database) -> None:
    async with database.transaction() as connection:
        await connection.execute(
            """
            INSERT INTO webhook_events (
                event_id, event_type, payment_id, raw_body, received_at, status
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("evt-1", "payment.confirmed", "pay-1", b"{}", 1000, "received"),
        )

    async with database.read() as connection:
        cursor = await connection.execute("SELECT * FROM webhook_events WHERE event_id = ?", ("evt-1",))
        row = await cursor.fetchone()
        await cursor.close()

    assert row is not None
    assert row["attempts"] == 0
    assert bytes(row["raw_body"]) == b"{}"
