"""Settings validation tests."""

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.core.config import Settings
from tests.conftest import make_settings


def _set_required_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **overrides: str) -> dict[str, str]:
    env = {
        "BOT_TOKEN": "test-bot-token",
        "CHANNEL_ID": "-1001234567890",
        "ANEEPAY_API_BASE_URL": "https://api.aneepay.test/",
        "ANEEPAY_API_KEY": "test-api-key",
        "WEBHOOK_SECRET": "test-webhook-secret",
        "PUBLIC_BASE_URL": "https://bot.aneepay.test/",
        "CHECKOUT_BASE_URL": "https://pay.aneepay.test/",
        "DB_PATH": str(tmp_path / "bot.db"),
    }
    env.update(overrides)
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return env


def test_loads_required_values_and_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_required_env(monkeypatch, tmp_path)

    settings = Settings(_env_file=None)

    assert settings.bot_token.get_secret_value() == "test-bot-token"
    assert settings.channel_id == "-1001234567890"
    assert settings.aneepay_api_base_url == "https://api.aneepay.test"
    assert settings.checkout_base_url == "https://pay.aneepay.test"
    assert settings.public_base_url == "https://bot.aneepay.test"
    assert settings.db_path == tmp_path / "bot.db"
    assert settings.port == 9000
    assert settings.log_level == "INFO"
    assert settings.invite_ttl_hours == 24
    assert settings.webhook_max_body_bytes == 1_048_576
    assert settings.event_retry_max == 5
    assert settings.event_retry_backoff == 1.5


def test_default_db_path_is_data_volume() -> None:
    assert Settings.model_fields["db_path"].default == Path("/data/bot.db")


@pytest.mark.parametrize(
    "missing_name",
    [
        "BOT_TOKEN",
        "CHANNEL_ID",
        "ANEEPAY_API_BASE_URL",
        "ANEEPAY_API_KEY",
        "WEBHOOK_SECRET",
        "PUBLIC_BASE_URL",
        "CHECKOUT_BASE_URL",
    ],
)
def test_missing_required_variable_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, missing_name: str) -> None:
    env = _set_required_env(monkeypatch, tmp_path)
    monkeypatch.delenv(missing_name)
    del env[missing_name]

    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None)

    assert missing_name.lower() in str(exc_info.value).lower()


@pytest.mark.parametrize("url_field", ["aneepay_api_base_url", "public_base_url", "checkout_base_url"])
def test_urls_require_http_scheme(tmp_path: Path, url_field: str) -> None:
    with pytest.raises(ValidationError, match="http"):
        make_settings(tmp_path, **{url_field: "ftp://example.com"})


@pytest.mark.parametrize("url_field", ["aneepay_api_base_url", "public_base_url", "checkout_base_url"])
def test_urls_are_normalized_without_trailing_slash(tmp_path: Path, url_field: str) -> None:
    settings = make_settings(tmp_path, **{url_field: "https://example.com/base/"})

    assert getattr(settings, url_field) == "https://example.com/base"


def test_invalid_channel_id_rejected(tmp_path: Path) -> None:
    for channel_id in ("12345", "-12345", "channel", "@"):
        with pytest.raises(ValidationError, match="CHANNEL_ID"):
            make_settings(tmp_path, channel_id=channel_id)


def test_valid_channel_username(tmp_path: Path) -> None:
    assert make_settings(tmp_path, channel_id="@my_channel").channel_id == "@my_channel"


@pytest.mark.parametrize("port", [0, 65536, -1])
def test_port_bounds(tmp_path: Path, port: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(tmp_path, port=port)


def test_port_boundary_values_valid(tmp_path: Path) -> None:
    assert make_settings(tmp_path, port=1).port == 1
    assert make_settings(tmp_path, port=65535).port == 65535


def test_invite_ttl_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        make_settings(tmp_path, invite_ttl_hours=0)


def test_db_path_cannot_be_directory(tmp_path: Path) -> None:
    directory = tmp_path / "directory"
    directory.mkdir()

    with pytest.raises(ValidationError, match="DB_PATH"):
        make_settings(tmp_path, db_path=directory)


def test_db_path_must_be_writable(tmp_path: Path) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    readonly_dir = tmp_path / "readonly"
    readonly_dir.mkdir()
    readonly_dir.chmod(0o500)
    try:
        with pytest.raises(ValidationError, match="DB_PATH"):
            make_settings(tmp_path, db_path=readonly_dir / "bot.db")
    finally:
        readonly_dir.chmod(0o700)


def test_log_level_is_normalized_and_validated(tmp_path: Path) -> None:
    assert make_settings(tmp_path, log_level="debug").log_level == "DEBUG"
    with pytest.raises(ValidationError):
        make_settings(tmp_path, log_level="TRACE")


def test_secrets_are_masked_in_repr_and_validation_errors(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    rendered = repr(settings)

    assert "test-bot-token" not in rendered
    assert "test-api-key" not in rendered
    assert "test-webhook-secret" not in rendered
    assert "**********" in rendered

    with pytest.raises(ValidationError) as exc_info:
        make_settings(tmp_path, aneepay_api_base_url="not-a-url")
    message = str(exc_info.value)
    assert "test-bot-token" not in message
    assert "test-api-key" not in message
    assert "test-webhook-secret" not in message
