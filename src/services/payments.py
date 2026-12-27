"""Payment attempt selection and creation service."""

from src.api.client import AneepayApiClient
from src.core.config import Settings
from src.repository import Payment, Repository


class PaymentServiceError(Exception):
    """Base domain error for payment start flows."""


class LinkNotOwnedError(PaymentServiceError):
    """The requested link does not belong to the configured account."""


class LinkInactiveError(PaymentServiceError):
    """The requested link is expired or closed."""


class PaymentService:
    """Coordinates ownership checks, prepare calls and active attempts."""

    def __init__(self, repository: Repository, api_client: AneepayApiClient, settings: Settings) -> None:
        """Initialize the service with its dependencies."""
        self._repository = repository
        self._api_client = api_client
        self._settings = settings

    async def start_payment(self, slug: str, telegram_user_id: int) -> Payment:
        """Return an existing active attempt or prepare and save a new one."""
        active = await self._repository.get_active_attempt(slug, telegram_user_id)
        if active is not None:
            return active

        owned_link = await self._api_client.find_owned_link(slug)
        if owned_link is None:
            raise LinkNotOwnedError(slug)
        if owned_link.status != "active":
            raise LinkInactiveError(slug)

        link = await self._api_client.get_link(slug)
        if link.status != "active":
            raise LinkInactiveError(slug)

        prepared = await self._api_client.prepare_link_payment(slug)
        payment, _created = await self._repository.create_attempt_or_get_active(
            str(prepared.id),
            slug,
            telegram_user_id,
        )
        return payment

    async def get_latest_payment(self, telegram_user_id: int) -> Payment | None:
        """Return the user's active or latest payment attempt."""
        return await self._repository.get_latest_payment(telegram_user_id)
