import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas import ModelInput, ModelProposal, Refund, Ticket, TriageResponse

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture
def ticket():
    return json.loads((FIXTURES / "ticket.json").read_bytes())


@pytest.fixture
def proposal():
    return json.loads((FIXTURES / "proposals.json").read_bytes())[0]["proposal"]


def test_ticket_accepts_json_and_decoded_input(ticket):
    parsed = Ticket.model_validate(ticket)
    assert parsed == Ticket.model_validate_json(json.dumps(ticket))
    assert (parsed.received_at - parsed.purchases[0].at).total_seconds() == 4.5 * 3600
    assert Ticket.model_validate({**ticket, "purchases": []}).purchases == []
    with pytest.raises(ValidationError):
        Ticket.model_validate({"tickets": [ticket]})
    with pytest.raises(ValidationError):
        ModelInput.model_validate(ticket)


@pytest.mark.parametrize("change", [
    {"id": " "}, {"body": ""}, {"received_at": "2026-05-03T10:00:00"},
    {"received_at": 123}, {"app_opens_since_renewal": -1},
    {"app_opens_since_renewal": True}, {"unexpected": 1},
])
def test_malformed_ticket(ticket, change):
    with pytest.raises(ValidationError):
        Ticket.model_validate({**ticket, **change})


@pytest.mark.parametrize("change", [
    {"type": "monthly"}, {"status": "renewal"}, {"at": "yesterday"},
    {"amount_inr": -1}, {"amount_inr": 2.5}, {"amount_inr": "249"},
])
def test_malformed_purchase(ticket, change):
    ticket["purchases"][0].update(change)
    with pytest.raises(ValidationError):
        Ticket.model_validate(ticket)


@pytest.mark.parametrize("raw", ["Here is the answer", '{"category":', "[]"])
def test_malformed_model_output(raw):
    with pytest.raises(ValidationError):
        ModelProposal.model_validate_json(raw)


@pytest.mark.parametrize("change", [
    {"category": "vip"}, {"severity": "critical"}, {"language": "unknown"},
    {"confidence": -0.1}, {"confidence": 1.1}, {"confidence": True},
    {"confidence": float("nan")}, {"confidence": "0.9"}, {"abstain": "false"},
    {"risks": ["imaginary"]}, {"refund": {"approved": True, "amount_inr": 249}},
    {"amount_inr": 249}, {"needs_human": False}, {"acknowledgement": "   "},
])
def test_invalid_or_unauthorized_proposal_fields(proposal, change):
    with pytest.raises(ValidationError):
        ModelProposal.model_validate({**proposal, **change})


def test_explicit_uncertainty_required(proposal):
    for score in (0, 1):
        result = ModelProposal.model_validate({**proposal, "confidence": score, "abstain": True})
        assert result.abstain and result.confidence == score
    del proposal["abstain"]
    with pytest.raises(ValidationError):
        ModelProposal.model_validate(proposal)


def test_approval_and_review_can_coexist():
    result = TriageResponse(
        category="billing_dispute", severity="high", needs_human=True, confidence=0.9,
        refund=Refund(approved=True, amount_inr=249, reason="Eligible renewal"),
        reply_draft="Your refund is approved. We'll review the renewal separately.",
    )
    assert result.needs_human and result.refund.approved
    assert TriageResponse.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(("approved", "amount"), [(False, 249), (True, 0), (True, -1)])
def test_inconsistent_refund(approved, amount):
    with pytest.raises(ValidationError):
        Refund(approved=approved, amount_inr=amount, reason="Test")
