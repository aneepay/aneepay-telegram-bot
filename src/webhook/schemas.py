"""Parsing and validation for webhook v2 and legacy v1 payloads."""

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

UUID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
DECIMAL_PATTERN = r"^\d+(?:\.\d+)?$"
UINT128_PATTERN = r"^(?:0|[1-9][0-9]*)$"
TIMESTAMP_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$"
TX_HASH_PATTERN = r"^0x[0-9a-fA-F]{64}$"
ADDRESS_PATTERN = r"^0x[0-9a-fA-F]{40}$"

DecimalStr = Annotated[str, Field(pattern=DECIMAL_PATTERN)]


class WebhookPayloadError(ValueError):
    """Webhook payload is malformed or violates the contract."""


class UnsupportedEventTypeError(WebhookPayloadError):
    """Webhook event_type is not supported by this bot version."""


class EventKind(StrEnum):
    """Normalized event kinds handled by the bot."""

    PAYMENT_CONFIRMED = "payment.confirmed"
    PAYMENT_REFUNDED = "payment.refunded"
    SUBSCRIPTION_CANCELLED = "subscription.cancelled"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class V2Payout(_StrictModel):
    """Net payout recipient for split or batch v2 payments."""

    address: str = Field(pattern=ADDRESS_PATTERN)
    amount: DecimalStr


class PaymentConfirmedV2(_StrictModel):
    """v2 payment.confirmed payload."""

    version: Literal[2]
    event_id: str = Field(min_length=1)
    event_type: Literal["payment.confirmed"]
    payment_id: str = Field(pattern=UUID_PATTERN)
    operation_id: str = Field(pattern=UINT128_PATTERN)
    timestamp: str = Field(pattern=TIMESTAMP_PATTERN)
    tx_hash: str = Field(pattern=TX_HASH_PATTERN)
    chain_id: int = Field(ge=1)
    network: Literal["polygon", "amoy"]
    is_sandbox: bool
    fee: DecimalStr
    net_amount: DecimalStr
    payouts: list[V2Payout] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_payouts(self) -> "PaymentConfirmedV2":
        if "payouts" in self.model_fields_set and not self.payouts:
            raise ValueError("payouts must contain at least one item when present")
        return self


class PaymentRefundedV2(_StrictModel):
    """v2 payment.refunded payload."""

    version: Literal[2]
    event_id: str = Field(min_length=1)
    event_type: Literal["payment.refunded"]
    payment_id: str = Field(pattern=UUID_PATTERN)
    operation_id: str = Field(pattern=UINT128_PATTERN)
    timestamp: str = Field(pattern=TIMESTAMP_PATTERN)
    refund_id: str = Field(min_length=1)
    refund_amount: DecimalStr
    payment_amount: DecimalStr
    is_full: bool


class SubscriptionCancelledV2(_StrictModel):
    """v2 subscription.cancelled payload."""

    version: Literal[2]
    event_id: str = Field(min_length=1)
    event_type: Literal["subscription.cancelled"]
    payment_id: str = Field(pattern=UUID_PATTERN)
    operation_id: str = Field(pattern=UINT128_PATTERN)
    timestamp: str = Field(pattern=TIMESTAMP_PATTERN)
    subscription_id: str = Field(min_length=1)
    status: str = Field(min_length=1)
    reason: str | None = None

    @model_validator(mode="after")
    def _validate_reason(self) -> "SubscriptionCancelledV2":
        if "reason" in self.model_fields_set and self.reason is None:
            raise ValueError("reason must be a non-empty string when present")
        if self.reason is not None and not self.reason:
            raise ValueError("reason must not be empty")
        return self


class LegacyPayout(_StrictModel):
    """Net payout recipient in a legacy v1 payload."""

    address: str = Field(pattern=ADDRESS_PATTERN)
    amount: DecimalStr


class LegacyV1(_StrictModel):
    """Legacy v1 success webhook payload."""

    version: Literal[1]
    event_id: str = Field(pattern=UUID_PATTERN)
    operation_id: int = Field(ge=0)
    status: Literal["success"]
    timestamp: int | float
    tx_hash: str | None
    chain_id: int
    network: Literal["polygon", "amoy"]
    is_sandbox: bool
    fee: DecimalStr | None
    net_amount: DecimalStr | None
    payouts: list[LegacyPayout] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_payouts(self) -> "LegacyV1":
        if "payouts" in self.model_fields_set and not self.payouts:
            raise ValueError("payouts must contain at least one item when present")
        return self


@dataclass(frozen=True, slots=True)
class ParsedWebhookEvent:
    """Normalized webhook event ready to store and process."""

    event_id: str
    event_type: str
    kind: EventKind
    payment_id: str
    is_full: bool | None = None


_V2_MODELS: dict[str, tuple[type[BaseModel], EventKind]] = {
    "payment.confirmed": (PaymentConfirmedV2, EventKind.PAYMENT_CONFIRMED),
    "payment.refunded": (PaymentRefundedV2, EventKind.PAYMENT_REFUNDED),
    "subscription.cancelled": (SubscriptionCancelledV2, EventKind.SUBSCRIPTION_CANCELLED),
}


def _decode_json(raw_body: bytes | str) -> dict[str, Any]:
    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WebhookPayloadError("Malformed JSON payload") from exc
    if not isinstance(payload, dict):
        raise WebhookPayloadError("Webhook payload must be a JSON object")
    return payload


def _parse_v2(event_type: str, payload: dict[str, Any]) -> ParsedWebhookEvent:
    model_info = _V2_MODELS.get(event_type)
    if model_info is None:
        raise UnsupportedEventTypeError(f"Unsupported event_type: {event_type!r}")
    model_type, kind = model_info
    try:
        model = model_type.model_validate(payload)
    except ValidationError as exc:
        raise WebhookPayloadError("Webhook v2 payload failed validation") from exc
    is_full = getattr(model, "is_full", None)
    return ParsedWebhookEvent(
        event_id=model.event_id,  # type: ignore[attr-defined]
        event_type=event_type,
        kind=kind,
        payment_id=model.payment_id,  # type: ignore[attr-defined]
        is_full=is_full,
    )


def _parse_legacy(payload: dict[str, Any]) -> ParsedWebhookEvent:
    try:
        model = LegacyV1.model_validate(payload)
    except ValidationError as exc:
        raise WebhookPayloadError("Legacy webhook payload failed validation") from exc
    return ParsedWebhookEvent(
        event_id=model.event_id,
        event_type="legacy",
        kind=EventKind.PAYMENT_CONFIRMED,
        payment_id=model.event_id,
    )


def parse_webhook_payload(raw_body: bytes | str) -> ParsedWebhookEvent:
    """Parse a v2 payload or a legacy v1 success payload."""
    payload = _decode_json(raw_body)
    if "event_type" in payload:
        event_type = payload.get("event_type")
        if not isinstance(event_type, str):
            raise WebhookPayloadError("event_type must be a string")
        return _parse_v2(event_type, payload)
    return _parse_legacy(payload)
