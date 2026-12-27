"""Async HTTP client for the AneePay API."""

import asyncio
from http import HTTPStatus
from typing import TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel, SecretStr

from src.api.models import LinkListResponse, LinkOut, PreparedPaymentOut

_PAGE_LIMIT = 100
_ModelT = TypeVar("_ModelT", bound=BaseModel)


class AneepayApiError(Exception):
    """Base error for AneePay API failures."""

    def __init__(self, detail: str = "", *, status_code: int | None = None) -> None:
        """Store an error detail and optional HTTP status code."""
        super().__init__(detail or f"AneePay API error (status={status_code})")
        self.detail = detail
        self.status_code = status_code


class AneepayApiUnavailableError(AneepayApiError):
    """AneePay API is unreachable or returned an invalid response."""


class AneepayApiAuthError(AneepayApiError):
    """AneePay API rejected the configured API key."""


class LinkNotFoundError(AneepayApiError):
    """Payment link was not found."""


class LinkUnavailableError(AneepayApiError):
    """Payment link is expired or closed."""


class RateLimitedError(AneepayApiError):
    """AneePay API rate-limited the request."""


def _response_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text[:300]
    if isinstance(payload, dict):
        detail = payload.get("detail") or payload.get("error") or payload.get("message")
        if detail is not None:
            return str(detail)[:300]
    return ""


class AneepayApiClient:
    """HTTP client for link ownership, public link lookup and payment prepare."""

    def __init__(  # noqa: PLR0913
        self,
        base_url: str,
        api_key: SecretStr | str,
        *,
        timeout: float = 10.0,
        max_retries: int = 1,
        retry_backoff: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Initialize the client without opening a connection."""
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key if isinstance(api_key, SecretStr) else SecretStr(api_key)
        self._timeout = timeout
        self._max_retries = max(0, max_retries)
        self._retry_backoff = max(0.0, retry_backoff)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def __repr__(self) -> str:
        """Return a representation without the API key."""
        return f"AneepayApiClient(base_url={self._base_url!r})"

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout, transport=self._transport)
        return self._client

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        client = self._client
        self._client = None
        if client is not None:
            await client.aclose()

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key.get_secret_value()}"}

    async def _sleep_before_retry(self, attempt: int) -> None:
        if self._retry_backoff > 0:
            await asyncio.sleep(self._retry_backoff * (2**attempt))

    async def _get(
        self,
        path: str,
        *,
        params: dict[str, int] | None = None,
        auth: bool = False,
    ) -> httpx.Response:
        client = self._get_client()
        headers = self._auth_headers() if auth else None
        attempt = 0
        while True:
            try:
                response = await client.get(path, params=params, headers=headers)
            except httpx.HTTPError as exc:
                if attempt >= self._max_retries:
                    raise AneepayApiUnavailableError("AneePay API request failed") from exc
                await self._sleep_before_retry(attempt)
                attempt += 1
                continue
            if response.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
                if attempt >= self._max_retries:
                    raise AneepayApiUnavailableError(
                        "AneePay API is temporarily unavailable",
                        status_code=response.status_code,
                    )
                await self._sleep_before_retry(attempt)
                attempt += 1
                continue
            return response

    async def _post(self, path: str) -> httpx.Response:
        client = self._get_client()
        try:
            response = await client.post(path)
        except httpx.HTTPError as exc:
            raise AneepayApiUnavailableError("AneePay API request failed") from exc
        if response.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
            raise AneepayApiUnavailableError(
                "AneePay API is temporarily unavailable",
                status_code=response.status_code,
            )
        return response

    def _raise_for_status(self, response: httpx.Response) -> None:
        status_code = response.status_code
        if status_code < HTTPStatus.BAD_REQUEST:
            return
        detail = _response_detail(response)
        if status_code in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}:
            raise AneepayApiAuthError(detail, status_code=status_code)
        if status_code == HTTPStatus.NOT_FOUND:
            raise LinkNotFoundError(detail, status_code=status_code)
        if status_code == HTTPStatus.GONE:
            raise LinkUnavailableError(detail, status_code=status_code)
        if status_code == HTTPStatus.TOO_MANY_REQUESTS:
            raise RateLimitedError(detail, status_code=status_code)
        raise AneepayApiError(detail, status_code=status_code)

    def _parse(self, response: httpx.Response, model: type[_ModelT]) -> _ModelT:
        try:
            return model.model_validate(response.json())
        except ValueError as exc:
            raise AneepayApiUnavailableError("Invalid response from AneePay API") from exc

    async def find_owned_link(self, slug: str) -> LinkOut | None:
        """Find an exact-slug link across all pages of the account link list."""
        page = 1
        while True:
            response = await self._get(
                f"{self._base_url}/links",
                params={"page": page, "limit": _PAGE_LIMIT},
                auth=True,
            )
            self._raise_for_status(response)
            payload = self._parse(response, LinkListResponse)
            for item in payload.items:
                if item.slug == slug:
                    return item
            if not payload.has_next:
                return None
            page += 1

    async def get_link(self, slug: str) -> LinkOut:
        """Fetch the public link description."""
        encoded_slug = quote(slug, safe="")
        response = await self._get(f"{self._base_url}/links/{encoded_slug}")
        self._raise_for_status(response)
        return self._parse(response, LinkOut)

    async def prepare_link_payment(self, slug: str) -> PreparedPaymentOut:
        """Prepare a payment for a link without automatic retries."""
        encoded_slug = quote(slug, safe="")
        response = await self._post(f"{self._base_url}/links/{encoded_slug}/prepare")
        self._raise_for_status(response)
        return self._parse(response, PreparedPaymentOut)
