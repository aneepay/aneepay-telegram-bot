"""SQLite connection management, migrations and transactions."""

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

_MIGRATION_RE = re.compile(r"^(\d+)_.*\.sql$")
BUSY_TIMEOUT_MS = 5000


def _migration_files(migrations_dir: Path) -> list[tuple[int, Path]]:
    migrations: dict[int, Path] = {}
    for path in sorted(migrations_dir.glob("*.sql")):
        match = _MIGRATION_RE.fullmatch(path.name)
        if match is None:
            continue
        version = int(match.group(1))
        if version in migrations:
            raise ValueError(f"Duplicate migration version {version}")
        migrations[version] = path
    return sorted(migrations.items())


def _split_sql(script: str) -> list[str]:
    lines = [line for line in script.splitlines() if not line.strip().startswith("--")]
    body = "\n".join(lines)
    return [statement.strip() for statement in body.split(";") if statement.strip()]


class Database:
    """Owns a single aiosqlite connection and serializes access to it."""

    def __init__(self, path: Path, *, migrations_dir: Path | None = None) -> None:
        """Initialize the database wrapper without connecting."""
        self._path = Path(path)
        self._migrations_dir = migrations_dir or Path(__file__).resolve().parent / "migrations"
        self._connection: aiosqlite.Connection | None = None
        self._lock: asyncio.Lock | None = None

    @property
    def path(self) -> Path:
        """Return the SQLite database file path."""
        return self._path

    @property
    def is_connected(self) -> bool:
        """Return whether the database connection is open."""
        return self._connection is not None

    def _get_lock(self) -> "asyncio.Lock":
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def _require_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Database is not connected")
        return self._connection

    async def connect(self) -> None:
        """Open the SQLite connection, configure PRAGMAs and apply migrations."""
        if self._connection is not None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(self._path)
        connection.row_factory = aiosqlite.Row
        self._connection = connection
        try:
            await connection.execute("PRAGMA journal_mode=WAL")
            await connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            await connection.execute("PRAGMA foreign_keys=ON")
            await self._migrate(connection)
        except Exception:
            self._connection = None
            await connection.close()
            raise

    async def _migrate(self, connection: aiosqlite.Connection) -> None:
        cursor = await connection.execute("PRAGMA user_version")
        try:
            row = await cursor.fetchone()
        finally:
            await cursor.close()
        current = int(row[0]) if row is not None else 0

        for version, path in _migration_files(self._migrations_dir):
            if version <= current:
                continue
            statements = _split_sql(path.read_text(encoding="utf-8"))
            await connection.execute("BEGIN IMMEDIATE")
            try:
                for statement in statements:
                    await connection.execute(statement)
                await connection.execute(f"PRAGMA user_version = {version}")
            except Exception:
                await connection.rollback()
                raise
            else:
                await connection.commit()

    async def close(self) -> None:
        """Close the SQLite connection if it is open."""
        connection = self._connection
        self._connection = None
        if connection is not None:
            await connection.close()

    @asynccontextmanager
    async def read(self) -> AsyncIterator[aiosqlite.Connection]:
        """Yield the connection for a read-only operation."""
        connection = self._require_connection()
        async with self._get_lock():
            yield connection

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Yield the connection inside a serialized BEGIN IMMEDIATE transaction."""
        connection = self._require_connection()
        async with self._get_lock():
            await connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                await connection.rollback()
                raise
            else:
                await connection.commit()
