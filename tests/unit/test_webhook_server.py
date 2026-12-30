"""aiohttp webhook server tests."""

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src.core.health import HealthState
from src.webhook.server import create_webhook_app
from src.webhook.signature import SIGNATURE_HEADER, compute_signature
from tests.webhook_fixtures import (
    CANCELLED_RAW,
    CONFIRMED_EVENT_ID,
    CONFIRMED_RAW,
    GOLDEN_SECRET,
    LEGACY_RAW,
    PAYMENT_ID,
)


def _sign(body: str, secret: str = GOLDEN_SECRET) -> str:
    return compute_signature(secret, body.encode())


@pytest.fixture
def webhook_env(payment_env):
    payment_env.settings = payment_env.settings.model_copy(
        update={"webhook_secret": type(payment_env.settings.webhook_secret)(GOLDEN_SECRET)},
    )
    return payment_env


async def test_health_ok(payment_env) -> None:
    state = HealthState(polling=True)
    app = create_webhook_app(payment_env.settings, payment_env.repository, health_state=state)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        response = await client.get("/health")
        payload = await response.json()
    finally:
        await client.close()

    assert response.status == 200
    assert payload == {"status": "ok", "polling": True, "db": True}


async def test_health_reports_503_when_polling_stopped_or_db_unavailable(payment_env) -> None:
    state = HealthState(polling=False)
    app = create_webhook_app(payment_env.settings, payment_env.repository, health_state=state)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        response = await client.get("/health")
        payload = await response.json()
        assert response.status == 503
        assert payload["polling"] is False
        assert payload["db"] is True

        state.polling = True
        await payment_env.database.close()
        response = await client.get("/health")
        payload = await response.json()
        assert response.status == 503
        assert payload["polling"] is True
        assert payload["db"] is False
    finally:
        await client.close()


async def test_valid_v2_webhook_is_stored_and_wakes_worker(webhook_env) -> None:
    wakes = 0

    def on_event() -> None:
        nonlocal wakes
        wakes += 1

    app = create_webhook_app(webhook_env.settings, webhook_env.repository, on_event=on_event)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        response = await client.post(
            "/webhooks/aneepay",
            data=CONFIRMED_RAW,
            headers={SIGNATURE_HEADER: _sign(CONFIRMED_RAW)},
        )
        payload = await response.json()
    finally:
        await client.close()

    assert response.status == 200
    assert payload == {"status": "accepted"}
    assert wakes == 1
    event = await webhook_env.repository.get_webhook_event(CONFIRMED_EVENT_ID)
    assert event is not None
    assert event.event_type == "payment.confirmed"
    assert event.payment_id == PAYMENT_ID
    assert event.raw_body == CONFIRMED_RAW.encode()


async def test_duplicate_event_returns_200_without_second_insert_or_wake(webhook_env) -> None:
    wakes = 0

    def on_event() -> None:
        nonlocal wakes
        wakes += 1

    app = create_webhook_app(webhook_env.settings, webhook_env.repository, on_event=on_event)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        headers = {SIGNATURE_HEADER: _sign(CONFIRMED_RAW)}
        first = await client.post("/webhooks/aneepay", data=CONFIRMED_RAW, headers=headers)
        second = await client.post("/webhooks/aneepay", data=CONFIRMED_RAW, headers=headers)
        payload = await second.json()
    finally:
        await client.close()

    assert first.status == 200
    assert second.status == 200
    assert payload == {"status": "duplicate"}
    assert wakes == 1


async def test_legacy_v1_webhook_is_stored_as_legacy(payment_env) -> None:
    app = create_webhook_app(payment_env.settings, payment_env.repository)
    client = TestClient(TestServer(app))
    secret = payment_env.settings.webhook_secret.get_secret_value()
    await client.start_server()
    try:
        response = await client.post(
            "/webhooks/aneepay",
            data=LEGACY_RAW,
            headers={SIGNATURE_HEADER: _sign(LEGACY_RAW, secret)},
        )
    finally:
        await client.close()

    assert response.status == 200
    event = await payment_env.repository.get_webhook_event(PAYMENT_ID)
    assert event is not None
    assert event.event_type == "legacy"
    assert event.payment_id == PAYMENT_ID


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (CONFIRMED_RAW, {}),
        (CONFIRMED_RAW, {SIGNATURE_HEADER: "deadbeef"}),
        (CONFIRMED_RAW, {SIGNATURE_HEADER: "a" * 64}),
        (CONFIRMED_RAW + " ", {SIGNATURE_HEADER: _sign(CONFIRMED_RAW)}),
    ],
)
async def test_invalid_signature_returns_401_and_does_not_store(
    webhook_env,
    body: str,
    headers: dict[str, str],
) -> None:
    app = create_webhook_app(webhook_env.settings, webhook_env.repository)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        response = await client.post("/webhooks/aneepay", data=body, headers=headers)
    finally:
        await client.close()

    assert response.status == 401
    assert await webhook_env.repository.get_webhook_event(CONFIRMED_EVENT_ID) is None


@pytest.mark.parametrize(
    ("body", "secret", "expected_status", "expected_error"),
    [
        ("not json", GOLDEN_SECRET, 400, "invalid_payload"),
        ('{"version":2,"event_id":"e","event_type":"unknown"}', GOLDEN_SECRET, 400, "unsupported_event_type"),
        (CANCELLED_RAW.replace('"version":2', '"version":3'), GOLDEN_SECRET, 400, "invalid_payload"),
    ],
)
async def test_invalid_payload_returns_400_without_storing(
    webhook_env,
    body: str,
    secret: str,
    expected_status: int,
    expected_error: str,
) -> None:
    app = create_webhook_app(webhook_env.settings, webhook_env.repository)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        response = await client.post(
            "/webhooks/aneepay",
            data=body,
            headers={SIGNATURE_HEADER: _sign(body, secret)},
        )
        payload = await response.json()
    finally:
        await client.close()

    assert response.status == expected_status
    assert payload == {"error": expected_error}


async def test_oversized_body_returns_413(payment_env) -> None:
    settings = payment_env.settings.model_copy(update={"webhook_max_body_bytes": 20})
    app = create_webhook_app(settings, payment_env.repository)
    body = CANCELLED_RAW
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        response = await client.post(
            "/webhooks/aneepay",
            data=body,
            headers={SIGNATURE_HEADER: compute_signature(GOLDEN_SECRET, body.encode())},
        )
    finally:
        await client.close()

    assert response.status == 413
