"""SQLite repository for payments and webhook events."""

import time
from dataclasses import dataclass
from enum import StrEnum

import aiosqlite

from src.core.db import Database


class PaymentStatus(StrEnum):
    """Payment lifecycle statuses."""

    PENDING = "pending"
    PAID = "paid"
    GRANTED = "granted"
    REVOKED = "revoked"
    EXPIRED = "expired"
    REFUNDED = "refunded"


ACTIVE_STATUSES = (PaymentStatus.PENDING, PaymentStatus.PAID, PaymentStatus.GRANTED)

_SELECT_PAYMENT_BY_ID = """
    SELECT payment_id, slug, telegram_user_id, invite_link, invite_expires_at,
           status, created_at, updated_at
    FROM payments WHERE payment_id = ?
"""
_SELECT_ACTIVE_ATTEMPT = """
    SELECT payment_id, slug, telegram_user_id, invite_link, invite_expires_at,
           status, created_at, updated_at
    FROM payments
    WHERE slug = ? AND telegram_user_id = ? AND status IN ('pending', 'paid', 'granted')
    ORDER BY updated_at DESC, created_at DESC LIMIT 1
"""
_SELECT_LATEST_PAYMENT = """
    SELECT payment_id, slug, telegram_user_id, invite_link, invite_expires_at,
           status, created_at, updated_at
    FROM payments
    WHERE telegram_user_id = ?
    ORDER BY CASE WHEN status IN ('pending', 'paid', 'granted') THEN 0 ELSE 1 END,
             updated_at DESC, created_at DESC, rowid DESC
    LIMIT 1
"""


@dataclass(frozen=True, slots=True)
class Payment:
    """Stored payment attempt."""

    payment_id: str
    slug: str
    telegram_user_id: int
    invite_link: str | None
    invite_expires_at: int | None
    status: PaymentStatus
    created_at: int
    updated_at: int


class ActivePaymentExistsError(RuntimeError):
    """Raised when an active payment already exists for a slug and user."""

    def __init__(self, slug: str, telegram_user_id: int) -> None:
        """Store the conflicting attempt identity."""
        super().__init__(f"Active payment already exists for slug={slug!r}, user={telegram_user_id}")
        self.slug = slug
        self.telegram_user_id = telegram_user_id


def _timestamp(now: int | None) -> int:
    return int(time.time()) if now is None else now


def _row_to_payment(row: aiosqlite.Row) -> Payment:
    return Payment(
        payment_id=row["payment_id"],
        slug=row["slug"],
        telegram_user_id=row["telegram_user_id"],
        invite_link=row["invite_link"],
        invite_expires_at=row["invite_expires_at"],
        status=PaymentStatus(row["status"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


async def _fetch_payment(
    connection: aiosqlite.Connection,
    query: str,
    params: tuple[object, ...],
) -> Payment | None:
    cursor = await connection.execute(query, params)
    try:
        row = await cursor.fetchone()
    finally:
        await cursor.close()
    return _row_to_payment(row) if row is not None else None


class Repository:
    """Data access layer for the bot SQLite database."""

    def __init__(self, database: Database) -> None:
        """Initialize the repository with a database wrapper."""
        self._database = database

    async def create_payment(  # noqa: PLR0913
        self,
        payment_id: str,
        slug: str,
        telegram_user_id: int,
        *,
        status: PaymentStatus = PaymentStatus.PENDING,
        invite_link: str | None = None,
        invite_expires_at: int | None = None,
        now: int | None = None,
    ) -> Payment:
        """Insert a payment attempt, raising on an active-attempt conflict."""
        timestamp = _timestamp(now)
        try:
            async with self._database.transaction() as connection:
                await connection.execute(
                    """
                    INSERT INTO payments (
                        payment_id, slug, telegram_user_id, invite_link, invite_expires_at,
                        status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        payment_id,
                        slug,
                        telegram_user_id,
                        invite_link,
                        invite_expires_at,
                        status.value,
                        timestamp,
                        timestamp,
                    ),
                )
                payment = await _fetch_payment(
                    connection,
                    _SELECT_PAYMENT_BY_ID,
                    (payment_id,),
                )
        except aiosqlite.IntegrityError as exc:
            raise ActivePaymentExistsError(slug, telegram_user_id) from exc
        if payment is None:
            raise RuntimeError("Payment insert did not return a row")
        return payment

    async def create_attempt_or_get_active(
        self,
        payment_id: str,
        slug: str,
        telegram_user_id: int,
        *,
        now: int | None = None,
    ) -> tuple[Payment, bool]:
        """Insert a pending attempt or return the existing active one.

        Returns:
            Tuple of the payment and whether it was newly created.
        """
        timestamp = _timestamp(now)
        async with self._database.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO payments (
                    payment_id, slug, telegram_user_id, invite_link, invite_expires_at,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, NULL, NULL, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (payment_id, slug, telegram_user_id, PaymentStatus.PENDING.value, timestamp, timestamp),
            )
            inserted = cursor.rowcount == 1
            await cursor.close()
            if inserted:
                payment = await _fetch_payment(
                    connection,
                    _SELECT_PAYMENT_BY_ID,
                    (payment_id,),
                )
                if payment is None:
                    raise RuntimeError("Payment insert did not return a row")
                return payment, True
            existing = await self._get_active_attempt(connection, slug, telegram_user_id)
            if existing is None:
                raise ActivePaymentExistsError(slug, telegram_user_id)
            return existing, False

    async def _get_active_attempt(
        self,
        connection: aiosqlite.Connection,
        slug: str,
        telegram_user_id: int,
    ) -> Payment | None:
        return await _fetch_payment(
            connection,
            _SELECT_ACTIVE_ATTEMPT,
            (slug, telegram_user_id),
        )

    async def get_active_attempt(self, slug: str, telegram_user_id: int) -> Payment | None:
        """Return the active attempt for a slug and Telegram user."""
        async with self._database.read() as connection:
            return await self._get_active_attempt(connection, slug, telegram_user_id)

    async def get_latest_payment(self, telegram_user_id: int) -> Payment | None:
        """Return the user's active attempt if present, otherwise the newest one."""
        async with self._database.read() as connection:
            return await _fetch_payment(
                connection,
                _SELECT_LATEST_PAYMENT,
                (telegram_user_id,),
            )

    async def get_payment(self, payment_id: str) -> Payment | None:
        """Return a payment by AneePay payment id."""
        async with self._database.read() as connection:
            return await _fetch_payment(
                connection,
                _SELECT_PAYMENT_BY_ID,
                (payment_id,),
            )

    async def update_status(
        self,
        payment_id: str,
        status: PaymentStatus,
        *,
        now: int | None = None,
    ) -> Payment | None:
        """Update a payment status and timestamp."""
        timestamp = _timestamp(now)
        async with self._database.transaction() as connection:
            cursor = await connection.execute(
                "UPDATE payments SET status = ?, updated_at = ? WHERE payment_id = ?",
                (status.value, timestamp, payment_id),
            )
            updated = cursor.rowcount == 1
            await cursor.close()
            if not updated:
                return None
            return await _fetch_payment(
                connection,
                _SELECT_PAYMENT_BY_ID,
                (payment_id,),
            )

    async def set_invite(
        self,
        payment_id: str,
        invite_link: str | None,
        invite_expires_at: int | None,
        *,
        now: int | None = None,
    ) -> Payment | None:
        """Set or clear the invite link data for a payment."""
        timestamp = _timestamp(now)
        async with self._database.transaction() as connection:
            cursor = await connection.execute(
                """
                UPDATE payments
                SET invite_link = ?, invite_expires_at = ?, updated_at = ?
                WHERE payment_id = ?
                """,
                (invite_link, invite_expires_at, timestamp, payment_id),
            )
            updated = cursor.rowcount == 1
            await cursor.close()
            if not updated:
                return None
            return await _fetch_payment(
                connection,
                _SELECT_PAYMENT_BY_ID,
                (payment_id,),
            )
