"""Health-check state shared between polling and the HTTP server."""

from dataclasses import dataclass


@dataclass(slots=True)
class HealthState:
    """Runtime flags reported by the /health endpoint."""

    polling: bool = True
