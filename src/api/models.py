"""Pydantic models for the AneePay API responses."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ApiModel(BaseModel):
    """Base model ignoring unknown fields for forward compatibility."""

    model_config = ConfigDict(extra="ignore")


class SplitShare(ApiModel):
    """Recipient share of a split payment link."""

    address: str
    bps: int


class BatchRecipient(ApiModel):
    """Recipient of a batch payment link."""

    address: str
    amount: str


class PreviewRecipient(ApiModel):
    """Per-recipient payment preview."""

    address: str
    amount: str
    net: str


class PaymentPreview(ApiModel):
    """Payment amount breakdown."""

    total: str
    fee: str
    net: str
    recipients: list[PreviewRecipient] = Field(default_factory=list)


class LinkOut(ApiModel):
    """Payment link returned by AneePay."""

    slug: str
    kind: str
    status: str
    token: str
    network: str
    description: str = ""
    deadline: datetime
    cardinality: str
    max_payments: int | None = None
    amount: str | None = None
    shares: list[SplitShare] = Field(default_factory=list)
    recipients: list[BatchRecipient] = Field(default_factory=list)
    preview: PaymentPreview
    url: str = ""
    created_at: datetime
    successful_payments: int = 0
    remaining_payments: int | None = None


class LinkListResponse(ApiModel):
    """Paginated payment link list."""

    items: list[LinkOut]
    total: int
    page: int
    limit: int
    has_next: bool


class PreparedTransaction(ApiModel):
    """Unsigned transaction prepared for the payer wallet."""

    to: str
    data: str
    value: str = "0"
    chain_id: int


class PreparedPaymentOut(ApiModel):
    """Prepared payment returned by the prepare endpoint."""

    id: UUID
    operation_id: int
    status: str
    transaction: PreparedTransaction
    preview: PaymentPreview
    link_slug: str | None = None
