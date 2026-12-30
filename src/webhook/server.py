"""aiohttp HTTP server for AneePay webhooks and health checks."""

from collections.abc import Callable

import structlog
from aiohttp import web

from src.core.config import Settings
from src.core.health import HealthState
from src.repository import Repository
from src.webhook.schemas import (
    ParsedWebhookEvent,
    UnsupportedEventTypeError,
    WebhookPayloadError,
    parse_webhook_payload,
)
from src.webhook.signature import SIGNATURE_HEADER, verify_signature

logger = structlog.get_logger(__name__)

_READ_CHUNK_SIZE = 65_536


async def _read_limited_body(request: web.Request, limit: int) -> bytes:
    if request.content_length is not None and request.content_length > limit:
        raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
    body = bytearray()
    while True:
        chunk = await request.content.read(_READ_CHUNK_SIZE)
        if not chunk:
            break
        body.extend(chunk)
        if len(body) > limit:
            raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=len(body))
    return bytes(body)


def _health_handler(repository: Repository, health_state: HealthState) -> Callable:
    async def handle_health(_request: web.Request) -> web.Response:
        db_ok = await repository.ping()
        polling = health_state.polling
        healthy = db_ok and polling
        status = 200 if healthy else 503
        return web.json_response(
            {
                "status": "ok" if healthy else "error",
                "polling": polling,
                "db": db_ok,
            },
            status=status,
        )

    return handle_health


def _parse_payload_or_error(raw_body: bytes) -> ParsedWebhookEvent | web.Response:
    try:
        return parse_webhook_payload(raw_body)
    except UnsupportedEventTypeError as exc:
        logger.warning("webhook_event_type_unsupported", detail=str(exc))
        return web.json_response({"error": "unsupported_event_type"}, status=400)
    except WebhookPayloadError:
        logger.warning("webhook_payload_invalid")
        return web.json_response({"error": "invalid_payload"}, status=400)


def _webhook_handler(
    settings: Settings,
    repository: Repository,
    on_event: Callable[[], None] | None,
) -> Callable:
    async def handle_webhook(request: web.Request) -> web.Response:
        try:
            raw_body = await _read_limited_body(request, settings.webhook_max_body_bytes)
        except web.HTTPRequestEntityTooLarge:
            logger.warning("webhook_body_too_large")
            return web.json_response({"error": "payload_too_large"}, status=413)

        signature = request.headers.get(SIGNATURE_HEADER)
        if not verify_signature(settings.webhook_secret, raw_body, signature):
            logger.warning("webhook_signature_rejected")
            return web.json_response({"error": "invalid_signature"}, status=401)

        parsed = _parse_payload_or_error(raw_body)
        if isinstance(parsed, web.Response):
            return parsed

        inserted = await repository.insert_webhook_event(
            parsed.event_id,
            parsed.event_type,
            parsed.payment_id,
            raw_body,
        )
        if not inserted:
            logger.info(
                "webhook_event_duplicate",
                event_id=parsed.event_id,
                event_type=parsed.event_type,
                payment_id=parsed.payment_id,
            )
            return web.json_response({"status": "duplicate"})

        logger.info(
            "webhook_event_received",
            event_id=parsed.event_id,
            event_type=parsed.event_type,
            payment_id=parsed.payment_id,
        )
        if on_event is not None:
            on_event()
        return web.json_response({"status": "accepted"})

    return handle_webhook


def create_webhook_app(
    settings: Settings,
    repository: Repository,
    *,
    health_state: HealthState | None = None,
    on_event: Callable[[], None] | None = None,
) -> web.Application:
    """Build the aiohttp application with webhook and health routes."""
    state = health_state or HealthState()
    app = web.Application(client_max_size=settings.webhook_max_body_bytes)
    app.router.add_post("/webhooks/aneepay", _webhook_handler(settings, repository, on_event))
    app.router.add_get("/health", _health_handler(repository, state))
    return app
