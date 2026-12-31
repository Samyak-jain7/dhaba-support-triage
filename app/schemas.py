from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )


def _parse_timestamp(value: object) -> object:
    # HTTP validation sees decoded strings, even with strict field types.
    return datetime.fromisoformat(value) if isinstance(value, str) else value


Timestamp = Annotated[AwareDatetime, BeforeValidator(_parse_timestamp)]
Text = Annotated[str, Field(pattern=r"\S")]
Confidence = Annotated[float, Field(ge=0, le=1)]
Category = Literal[
    "refund_request", "billing_dispute", "cancellation", "access_issue",
    "technical_issue", "general_inquiry", "unclear",
]
Severity = Literal["low", "medium", "high"]
Risk = Literal[
    "suspected_injection", "fraud", "account_compromise", "third_party",
    "duplicate_debit", "consent_dispute", "autopay_dispute", "unclear_charge",
]


class Purchase(Contract):
    id: Text
    type: Literal["trial", "renewal"]
    amount_inr: int = Field(ge=0)
    status: Literal["initiated", "failed", "successful"]
    at: Timestamp


class Ticket(Contract):
    id: Text
    received_at: Timestamp
    subject: Text
    body: Text
    purchases: list[Purchase]
    app_opens_since_renewal: int = Field(ge=0)


class ModelInput(Contract):
    """Only sanitized text goes into the versioned user message."""

    subject: Text
    body: Text


class ModelProposal(Contract):
    """Untrusted observations. Only the server can decide money and routing."""

    category: Category
    severity: Severity
    language: Literal["english", "hinglish"]
    confidence: Confidence
    abstain: bool
    refund_requested: bool
    risks: list[Risk]
    acknowledgement: Text


class Refund(Contract):
    approved: bool
    amount_inr: int = Field(ge=0)
    reason: Text

    @model_validator(mode="after")
    def check_amount(self) -> Self:
        if self.approved != (self.amount_inr > 0):
            raise ValueError("Approved refunds require a positive amount, others require zero")
        return self


class TriageResponse(Contract):
    category: Category
    severity: Severity
    refund: Refund
    reply_draft: Text
    needs_human: bool
    confidence: Confidence
