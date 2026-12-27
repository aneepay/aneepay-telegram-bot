"""Application configuration loaded from environment variables."""

import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_CHANNEL_ID_RE = re.compile(r"^(?:-100\d+|@[A-Za-z0-9_]+)$")


class Settings(BaseSettings):
    """Bot settings with startup validation."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_token: SecretStr
    channel_id: str
    aneepay_api_base_url: str
    aneepay_api_key: SecretStr
    webhook_secret: SecretStr
    public_base_url: str
    checkout_base_url: str

    db_path: Path = Path("/data/bot.db")
    port: int = Field(default=9000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    invite_ttl_hours: int = Field(default=24, gt=0)
    poll_timeout_seconds: float = Field(default=25.0, gt=0)
    http_timeout_seconds: float = Field(default=10.0, gt=0)
    event_retry_max: int = Field(default=5, ge=0)
    event_retry_backoff: float = Field(default=1.5, ge=0)
    webhook_max_body_bytes: int = Field(default=1_048_576, gt=0)

    @field_validator("aneepay_api_base_url", "public_base_url", "checkout_base_url")
    @classmethod
    def _validate_http_url(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("URL must not be empty")
        parsed = urlsplit(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("URL must be an absolute http(s) URL")
        if any(char.isspace() for char in normalized):
            raise ValueError("URL must not contain whitespace")
        return normalized.rstrip("/")

    @field_validator("channel_id")
    @classmethod
    def _validate_channel_id(cls, value: str) -> str:
        normalized = value.strip()
        if not _CHANNEL_ID_RE.fullmatch(normalized):
            raise ValueError("CHANNEL_ID must be a numeric -100... id or an @username")
        return normalized

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.upper()
        return value

    @field_validator("db_path")
    @classmethod
    def _validate_db_path(cls, value: Path) -> Path:
        path = value.expanduser()
        if path.exists() and path.is_dir():
            raise ValueError("DB_PATH must point to a file")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError("DB_PATH parent directory is not writable") from exc
        target = path if path.exists() else path.parent
        if not os.access(target, os.W_OK):
            raise ValueError("DB_PATH is not writable")
        return path
