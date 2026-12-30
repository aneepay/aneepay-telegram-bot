"""Shared test fixtures."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
import pytest_asyncio
from aiogram.types import InlineKeyboardMarkup
from pydantic import SecretStr

from src.api.client import AneepayApiClient
from src.api.models import LinkOut, PreparedPaymentOut
from src.core.config import Settings
from src.core.db import Database
from src.repository import Repository
from src.services.invites import InviteService
from src.services.payments import PaymentService
from src.services.revoke import RevokeService

DEFAULT_PAYMENT_ID = UUID("550e8400-e29b-41d4-a716-446655440000")


def make_settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "bot_token": SecretStr("test-bot-token"),
        "channel_id": "-1001234567890",
        "aneepay_api_base_url": "https://api.aneepay.test/",
        "aneepay_api_key": SecretStr("test-api-key"),
        "webhook_secret": SecretStr("test-webhook-secret"),
        "public_base_url": "https://bot.aneepay.test/",
        "checkout_base_url": "https://pay.aneepay.test/",
        "db_path": tmp_path / "bot.db",
        "event_retry_backoff": 0,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def make_link(slug: str, *, status: str = "active") -> LinkOut:
    now = datetime.now(UTC)
    return LinkOut.model_validate(
        {
            "slug": slug,
            "kind": "standard",
            "status": status,
            "token": "usdt",
            "network": "polygon",
            "description": "Test link",
            "deadline": now.isoformat(),
            "cardinality": "one",
            "max_payments": None,
            "amount": "10",
            "shares": [],
            "recipients": [],
            "preview": {"total": "10", "fee": "0.05", "net": "9.95", "recipients": []},
            "url": f"/p/{slug}",
            "created_at": now.isoformat(),
            "successful_payments": 0,
            "remaining_payments": 1,
        }
    )


def make_prepared(payment_id: UUID = DEFAULT_PAYMENT_ID, slug: str = "demo") -> PreparedPaymentOut:
    return PreparedPaymentOut.model_validate(
        {
            "id": str(payment_id),
            "operation_id": 123,
            "status": "prepared",
            "transaction": {"to": "0xabc", "data": "0x123", "value": "0", "chain_id": 137},
            "preview": {"total": "10", "fee": "0.05", "net": "9.95", "recipients": []},
            "link_slug": slug,
        }
    )


class FakeAneepayApiClient:
    """Configurable stand-in for AneepayApiClient."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.owned_link: LinkOut | None = make_link("demo")
        self.link: LinkOut | None = make_link("demo")
        self.prepared_id: UUID = DEFAULT_PAYMENT_ID
        self.owned_error: Exception | None = None
        self.link_error: Exception | None = None
        self.prepare_error: Exception | None = None

    async def find_owned_link(self, slug: str) -> LinkOut | None:
        self.calls.append(("find_owned_link", slug))
        if self.owned_error is not None:
            raise self.owned_error
        return self.owned_link

    async def get_link(self, slug: str) -> LinkOut:
        self.calls.append(("get_link", slug))
        if self.link_error is not None:
            raise self.link_error
        if self.link is None:
            raise AssertionError("link is not configured")
        return self.link

    async def prepare_link_payment(self, slug: str) -> PreparedPaymentOut:
        self.calls.append(("prepare_link_payment", slug))
        if self.prepare_error is not None:
            raise self.prepare_error
        return make_prepared(self.prepared_id, slug)

    async def aclose(self) -> None:
        return None


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def fake_api() -> FakeAneepayApiClient:
    return FakeAneepayApiClient()


@pytest_asyncio.fixture
async def database(tmp_path: Path):
    db = Database(tmp_path / "bot.db")
    await db.connect()
    try:
        yield db
    finally:
        await db.close()


class FakeBot:
    """Configurable stand-in for aiogram Bot Telegram operations."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.create_error: Exception | None = None
        self.create_errors: list[Exception] = []
        self.revoke_error: Exception | None = None
        self.ban_error: Exception | None = None
        self.unban_error: Exception | None = None
        self.send_error: Exception | None = None
        self.invite_counter = 0
        self.invite_links: list[str] = []

    async def create_chat_invite_link(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(("create_chat_invite_link", kwargs))
        if self.create_errors:
            raise self.create_errors.pop(0)
        if self.create_error is not None:
            raise self.create_error
        self.invite_counter += 1
        link = "https://t.me/+invite" if self.invite_counter == 1 else f"https://t.me/+invite-{self.invite_counter}"
        self.invite_links.append(link)
        return SimpleNamespace(invite_link=link, expire_date=kwargs.get("expire_date"))

    async def revoke_chat_invite_link(self, **kwargs: object) -> bool:
        self.calls.append(("revoke_chat_invite_link", kwargs))
        if self.revoke_error is not None:
            raise self.revoke_error
        return True

    async def send_message(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(("send_message", kwargs))
        if self.send_error is not None:
            raise self.send_error
        return SimpleNamespace(message_id=1)

    async def ban_chat_member(self, **kwargs: object) -> bool:
        self.calls.append(("ban_chat_member", kwargs))
        if self.ban_error is not None:
            raise self.ban_error
        return True

    async def unban_chat_member(self, **kwargs: object) -> bool:
        self.calls.append(("unban_chat_member", kwargs))
        if self.unban_error is not None:
            raise self.unban_error
        return True

    @property
    def call_names(self) -> list[str]:
        return [name for name, _kwargs in self.calls]

    def calls_named(self, name: str) -> list[dict[str, object]]:
        return [kwargs for call_name, kwargs in self.calls if call_name == name]


@pytest_asyncio.fixture
async def payment_env(tmp_path: Path, settings: Settings, fake_api: FakeAneepayApiClient):
    db = Database(settings.db_path)
    await db.connect()
    repository = Repository(db)
    service = PaymentService(repository, fake_api, settings)  # type: ignore[arg-type]
    bot = FakeBot()
    invite_service = InviteService(repository, bot, settings)  # type: ignore[arg-type]
    revoke_service = RevokeService(repository, bot, settings)  # type: ignore[arg-type]
    env = SimpleNamespace(
        settings=settings,
        database=db,
        repository=repository,
        api=fake_api,
        service=service,
        bot=bot,
        invite_service=invite_service,
        revoke_service=revoke_service,
    )
    try:
        yield env
    finally:
        await db.close()


class FakeMessage:
    def __init__(self, user_id: int = 42) -> None:
        self.from_user = SimpleNamespace(id=user_id)
        self.answers: list[SimpleNamespace] = []

    async def answer(self, text: str, reply_markup: object | None = None) -> None:
        self.answers.append(SimpleNamespace(text=text, reply_markup=reply_markup))

    @property
    def last_text(self) -> str:
        return self.answers[-1].text

    @property
    def last_markup(self) -> InlineKeyboardMarkup | None:
        return self.answers[-1].reply_markup


@pytest.fixture
def http_client_factory():
    def factory(handler, **kwargs: object) -> AneepayApiClient:
        options: dict[str, object] = {
            "timeout": 1.0,
            "max_retries": 1,
            "retry_backoff": 0,
            "transport": httpx.MockTransport(handler),
        }
        options.update(kwargs)
        return AneepayApiClient(
            "https://api.aneepay.test",
            SecretStr("super-secret-api-key"),
            **options,  # type: ignore[arg-type]
        )

    return factory
