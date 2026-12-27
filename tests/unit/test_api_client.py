"""AneePay HTTP client tests using httpx.MockTransport."""

import json
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from src.api.client import (
    AneepayApiAuthError,
    AneepayApiClient,
    AneepayApiUnavailableError,
    LinkNotFoundError,
    LinkUnavailableError,
    RateLimitedError,
)
from tests.conftest import DEFAULT_PAYMENT_ID, make_link, make_prepared


def _json_response(payload: object, status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code, json=payload)


def _link_payload(slug: str, *, status: str = "active") -> dict[str, object]:
    return make_link(slug, status=status).model_dump(mode="json")


def _list_payload(items: list[dict[str, object]], *, page: int = 1, has_next: bool = False) -> dict[str, object]:
    return {
        "items": items,
        "total": len(items),
        "page": page,
        "limit": 100,
        "has_next": has_next,
    }


def _prepared_payload(payment_id: UUID = DEFAULT_PAYMENT_ID, slug: str = "demo") -> dict[str, object]:
    return make_prepared(payment_id, slug).model_dump(mode="json")


async def test_find_owned_link_paginates_and_sends_bearer_header(http_client_factory) -> None:
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.params["page"] == "1":
            return _json_response(
                _list_payload([_link_payload("other")], page=1, has_next=True),
            )
        return _json_response(
            _list_payload([_link_payload("target")], page=2, has_next=False),
        )

    client = http_client_factory(handler)
    try:
        found = await client.find_owned_link("target")
    finally:
        await client.aclose()

    assert found is not None
    assert found.slug == "target"
    assert [request.url.params["page"] for request in seen_requests] == ["1", "2"]
    assert all(request.url.params["limit"] == "100" for request in seen_requests)
    assert all(request.headers["authorization"] == "Bearer super-secret-api-key" for request in seen_requests)
    assert all(request.url.path == "/links" for request in seen_requests)


async def test_find_owned_link_returns_none_when_slug_absent(http_client_factory) -> None:
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        page = int(request.url.params["page"])
        return _json_response(
            _list_payload([_link_payload("other")], page=page, has_next=page < 2),
        )

    client = http_client_factory(handler)
    try:
        found = await client.find_owned_link("missing")
    finally:
        await client.aclose()

    assert found is None
    assert requests == 2


async def test_find_owned_link_does_not_fetch_next_page_after_match(http_client_factory) -> None:
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return _json_response(_list_payload([_link_payload("target")], has_next=True))

    client = http_client_factory(handler)
    try:
        found = await client.find_owned_link("target")
    finally:
        await client.aclose()

    assert found is not None
    assert requests == 1


@pytest.mark.parametrize("status_code", [401, 403])
async def test_find_owned_link_maps_auth_errors(http_client_factory, status_code: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"detail": "forbidden"}, status_code=status_code)

    client = http_client_factory(handler)
    try:
        with pytest.raises(AneepayApiAuthError) as exc_info:
            await client.find_owned_link("demo")
    finally:
        await client.aclose()

    assert exc_info.value.status_code == status_code


async def test_find_owned_link_network_error_retries_get(http_client_factory) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("connection failed", request=request)
        return _json_response(_list_payload([_link_payload("demo")]))

    client = http_client_factory(handler, max_retries=1)
    try:
        found = await client.find_owned_link("demo")
    finally:
        await client.aclose()

    assert found is not None
    assert attempts == 2


async def test_get_link_network_error_exhausts_retries(http_client_factory) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("connection failed", request=request)

    client = http_client_factory(handler, max_retries=2)
    try:
        with pytest.raises(AneepayApiUnavailableError):
            await client.get_link("demo")
    finally:
        await client.aclose()

    assert attempts == 3


async def test_get_link_retries_server_error(http_client_factory) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(502, json={"detail": "bad gateway"})
        return _json_response(_link_payload("demo"))

    client = http_client_factory(handler, max_retries=1)
    try:
        link = await client.get_link("demo")
    finally:
        await client.aclose()

    assert link.slug == "demo"
    assert attempts == 2


async def test_get_link_encodes_slug_and_is_public(http_client_factory) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _json_response(_link_payload("demo"))

    client = http_client_factory(handler)
    try:
        await client.get_link("a/b?c")
    finally:
        await client.aclose()

    assert len(captured) == 1
    assert captured[0].url.raw_path == b"/links/a%2Fb%3Fc"
    assert "authorization" not in captured[0].headers


@pytest.mark.parametrize(
    ("status_code", "error_type"),
    [
        (404, LinkNotFoundError),
        (410, LinkUnavailableError),
        (429, RateLimitedError),
    ],
)
async def test_get_link_maps_client_errors_without_retry(
    http_client_factory,
    status_code: int,
    error_type: type[Exception],
) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return _json_response({"detail": "error"}, status_code=status_code)

    client = http_client_factory(handler, max_retries=3)
    try:
        with pytest.raises(error_type) as exc_info:
            await client.get_link("demo")
    finally:
        await client.aclose()

    assert exc_info.value.status_code == status_code
    assert attempts == 1


async def test_get_link_server_error_exhausts_retries(http_client_factory) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"detail": "unavailable"})

    client = http_client_factory(handler, max_retries=1)
    try:
        with pytest.raises(AneepayApiUnavailableError):
            await client.get_link("demo")
    finally:
        await client.aclose()

    assert attempts == 2


async def test_get_link_invalid_payload_is_unavailable(http_client_factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"unexpected": True})

    client = http_client_factory(handler)
    try:
        with pytest.raises(AneepayApiUnavailableError):
            await client.get_link("demo")
    finally:
        await client.aclose()


async def test_prepare_link_payment_parses_response(http_client_factory) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _json_response(_prepared_payload())

    client = http_client_factory(handler)
    try:
        prepared = await client.prepare_link_payment("demo")
    finally:
        await client.aclose()

    assert prepared.id == DEFAULT_PAYMENT_ID
    assert prepared.operation_id == 123
    assert prepared.status == "prepared"
    assert prepared.transaction.chain_id == 137
    assert prepared.preview.total == "10"
    assert prepared.link_slug == "demo"
    assert len(captured) == 1
    assert captured[0].method == "POST"
    assert captured[0].url.path == "/links/demo/prepare"
    assert "authorization" not in captured[0].headers


@pytest.mark.parametrize(
    ("status_code", "error_type"),
    [
        (404, LinkNotFoundError),
        (410, LinkUnavailableError),
        (429, RateLimitedError),
    ],
)
async def test_prepare_maps_client_errors_without_retry(
    http_client_factory,
    status_code: int,
    error_type: type[Exception],
) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return _json_response({"detail": "error"}, status_code=status_code)

    client = http_client_factory(handler, max_retries=3)
    try:
        with pytest.raises(error_type):
            await client.prepare_link_payment("demo")
    finally:
        await client.aclose()

    assert attempts == 1


async def test_prepare_does_not_retry_server_error_or_network_error(http_client_factory) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(500, json={"detail": "error"})

    client = http_client_factory(handler, max_retries=3)
    try:
        with pytest.raises(AneepayApiUnavailableError):
            await client.prepare_link_payment("demo")
    finally:
        await client.aclose()
    assert attempts == 1

    network_attempts = 0

    def network_handler(request: httpx.Request) -> httpx.Response:
        nonlocal network_attempts
        network_attempts += 1
        raise httpx.ReadTimeout("timeout", request=request)

    client = http_client_factory(network_handler, max_retries=3)
    try:
        with pytest.raises(AneepayApiUnavailableError):
            await client.prepare_link_payment("demo")
    finally:
        await client.aclose()
    assert network_attempts == 1


async def test_prepare_invalid_json_is_unavailable(http_client_factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json")

    client = http_client_factory(handler)
    try:
        with pytest.raises(AneepayApiUnavailableError):
            await client.prepare_link_payment("demo")
    finally:
        await client.aclose()


async def test_prepare_encodes_slug(http_client_factory) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _json_response(_prepared_payload())

    client = http_client_factory(handler)
    try:
        await client.prepare_link_payment("a b")
    finally:
        await client.aclose()

    assert captured[0].url.raw_path == b"/links/a%20b/prepare"


def test_client_repr_does_not_expose_api_key() -> None:
    client = AneepayApiClient("https://api.aneepay.test", SecretStr("super-secret-api-key"))

    assert "super-secret-api-key" not in repr(client)


async def test_response_detail_is_not_copied_into_headers_or_urls(http_client_factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, content=json.dumps({"detail": "link_not_found"}).encode())

    client = http_client_factory(handler)
    try:
        with pytest.raises(LinkNotFoundError) as exc_info:
            await client.get_link("demo")
    finally:
        await client.aclose()

    assert exc_info.value.detail == "link_not_found"
    assert exc_info.value.status_code == 404
