"""Stdlib-only container healthcheck entrypoint."""

from __future__ import annotations

import http.client
import os
from http import HTTPStatus

DEFAULT_PORT = 9000
MIN_PORT = 1
MAX_PORT = 65535
INVALID_PORT = -1
DEFAULT_TIMEOUT_SECONDS = 3.0


def resolve_port() -> int:
    """Return the HTTP port from PORT or the default, falling back on invalid values."""
    raw_port = os.getenv("PORT", str(DEFAULT_PORT)).strip()
    try:
        port = int(raw_port)
    except ValueError:
        return INVALID_PORT
    if MIN_PORT <= port <= MAX_PORT:
        return port
    return INVALID_PORT


def check_health(port: int | None = None, host: str = "127.0.0.1") -> bool:
    """Check GET /health on the local webhook server."""
    target_port = resolve_port() if port is None else port
    if target_port < MIN_PORT:
        return False
    connection = http.client.HTTPConnection(host, target_port, timeout=DEFAULT_TIMEOUT_SECONDS)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
    except (OSError, http.client.HTTPException):
        return False
    else:
        return response.status == HTTPStatus.OK
    finally:
        connection.close()


def main() -> int:
    """Entrypoint for the Docker healthcheck."""
    return 0 if check_health() else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
