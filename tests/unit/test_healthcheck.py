"""Unit tests for the container healthcheck entrypoint."""

import http.client

import pytest

from src.core import healthcheck


class FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status


class FakeConnection:
    instances: list["FakeConnection"] = []
    next_status = 200
    next_error: Exception | None = None

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.request_args: tuple[str, str] | None = None
        self.closed = False
        self.status = type(self).next_status
        self.error = type(self).next_error
        FakeConnection.instances.append(self)

    def request(self, method: str, path: str) -> None:
        self.request_args = (method, path)

    def getresponse(self) -> FakeResponse:
        if self.error is not None:
            raise self.error
        return FakeResponse(self.status)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_connection(monkeypatch: pytest.MonkeyPatch):
    FakeConnection.instances = []
    FakeConnection.next_status = 200
    FakeConnection.next_error = None
    monkeypatch.setattr(healthcheck.http.client, "HTTPConnection", FakeConnection)
    return FakeConnection


def test_check_health_returns_true_on_ok(fake_connection):
    assert healthcheck.check_health(port=9100) is True

    connection = fake_connection.instances[0]
    assert connection.host == "127.0.0.1"
    assert connection.port == 9100
    assert connection.request_args == ("GET", "/health")
    assert connection.closed is True


def test_check_health_returns_false_on_non_200(fake_connection):
    fake_connection.next_status = 503

    assert healthcheck.check_health(port=9000) is False


def test_check_health_returns_false_on_network_error(fake_connection):
    fake_connection.next_error = OSError("connection refused")

    assert healthcheck.check_health(port=9000) is False


def test_check_health_returns_false_on_http_exception(fake_connection):
    fake_connection.next_error = http.client.HTTPException("bad response")

    assert healthcheck.check_health(port=9000) is False


def test_check_health_returns_false_on_invalid_port():
    assert healthcheck.check_health(port=0) is False
    assert healthcheck.check_health(port=-1) is False


def test_resolve_port_uses_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PORT", "8123")
    assert healthcheck.resolve_port() == 8123


@pytest.mark.parametrize("value", ["abc", "0", "65536", "-5", ""])
def test_resolve_port_rejects_invalid_env(monkeypatch: pytest.MonkeyPatch, value: str):
    monkeypatch.setenv("PORT", value)
    assert healthcheck.resolve_port() == -1


def test_resolve_port_defaults_to_9000(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PORT", raising=False)
    assert healthcheck.resolve_port() == 9000


def test_main_returns_status_code(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(healthcheck, "check_health", lambda: True)
    assert healthcheck.main() == 0
    monkeypatch.setattr(healthcheck, "check_health", lambda: False)
    assert healthcheck.main() == 1
