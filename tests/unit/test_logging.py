"""Structured logging masking tests."""

from src.core.logging import mask_secrets


def test_mask_secrets_masks_sensitive_keys() -> None:
    event = {
        "event": "test",
        "bot_token": "secret-token",
        "api_key": "secret-key",
        "authorization": "Bearer secret",
        "webhook_secret": "secret-hook",
        "signature": "abc",
        "slug": "demo",
        "user_id": 42,
    }

    masked = mask_secrets(None, "info", event)

    assert masked["event"] == "test"
    assert masked["slug"] == "demo"
    assert masked["user_id"] == 42
    assert masked["bot_token"] == "***"
    assert masked["api_key"] == "***"
    assert masked["authorization"] == "***"
    assert masked["webhook_secret"] == "***"
    assert masked["signature"] == "***"
    assert event["bot_token"] == "secret-token"
