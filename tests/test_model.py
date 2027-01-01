import json
from pathlib import Path

import anthropic
import httpx
import pytest

from app import model
from app.model import MODEL, TIMEOUT_SECONDS, ModelUnavailable, claude, reviewed_input
from app.schemas import Ticket
from app.storage import RunInfo, Store
from app.triage import triage

FIXTURES = Path(__file__).parents[1] / "fixtures"
PROPOSAL = json.loads((FIXTURES / "proposals.json").read_bytes())[0]["proposal"]


@pytest.fixture
def ticket():
    return Ticket.model_validate_json((FIXTURES / "ticket.json").read_bytes())


@pytest.fixture
def message(ticket):
    return reviewed_input(ticket, FIXTURES / "reviewed_inputs.json")


@pytest.fixture
def transport(monkeypatch):
    """Keep real SDK serialization and parsing, replace all outbound HTTP."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "offline-test-only")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    sdk = anthropic.Anthropic
    calls = []

    def install(*outcomes):
        def respond(request):
            calls.append(request)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        def client(**kwargs):
            assert "api_key" not in kwargs and "auth_token" not in kwargs
            assert kwargs["max_retries"] == 0
            return sdk(
                http_client=httpx.Client(transport=httpx.MockTransport(respond)),
                **kwargs,
            )

        monkeypatch.setattr(anthropic, "Anthropic", client)
        return calls

    return install


def provider_reply(text, stop="end_turn"):
    return httpx.Response(200, json={
        "type": "message", "id": "msg_test", "model": MODEL, "role": "assistant",
        "content": [{"type": "text", "text": text}], "stop_reason": stop,
        "usage": {"input_tokens": 15, "output_tokens": 45},
    })


def test_sdk_only_sends_reviewed_message_and_closed_schema(ticket, message, transport):
    calls = transport(provider_reply(json.dumps(PROPOSAL)))
    assert claude(message).model_dump() == PROPOSAL
    request, = calls
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.extensions["timeout"]["read"] == TIMEOUT_SECONDS
    data = json.loads(request.content)
    assert data["model"] == MODEL
    assert data["messages"] == [{"role": "user", "content": message.model_dump_json()}]
    assert all(s.encode() not in request.content for s in (
        ticket.id, ticket.body, ticket.purchases[0].id, "amount_inr", "app_opens_since_renewal",
    ))
    schema = data["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False
    assert not {"refund", "needs_human", "amount_inr"} & schema["properties"].keys()


@pytest.mark.parametrize("status", [400, 403, 404])
def test_custom_model_rejection_fails_closed_without_switching_models(
    monkeypatch, ticket, message, transport, tmp_path, status
):
    selected = "claude-test-20990101"
    monkeypatch.setattr(model, "MODEL", selected)
    calls = transport(httpx.Response(status, json={"error": "private-provider-marker"}))
    result = triage(
        ticket, Store(tmp_path / "test.db"), infer=lambda: claude(message),
        run=RunInfo("live", selected, model.PROMPT_VERSION, "policy-v1"),
    )
    request, = calls
    assert request.url.host == "api.anthropic.com"
    assert json.loads(request.content)["model"] == selected
    assert result.needs_human and not result.refund.approved and result.refund.amount_inr == 0
    assert "private-provider-marker" not in result.model_dump_json()


@pytest.mark.parametrize("bad", [
    "Here is the answer", '{"category":', json.dumps(PROPOSAL | {"category": "invented"}),
    json.dumps(PROPOSAL | {"confidence": 1.5}), json.dumps(PROPOSAL | {"refund": True}),
    json.dumps({k: v for k, v in PROPOSAL.items() if k != "abstain"}),
])
def test_malformed_proposal_retries_once_then_routes_to_review(
    bad, ticket, message, transport, tmp_path
):
    calls = transport(provider_reply(bad), provider_reply(bad))
    result = triage(
        ticket, Store(tmp_path / "test.db"), infer=lambda: claude(message),
        run=RunInfo("live", MODEL, "triage-v1", "policy-v1"),
    )
    assert len(calls) == 2
    assert result.needs_human and result.refund.amount_inr == 0


def test_transient_provider_error_can_recover(message, transport):
    calls = transport(httpx.Response(503), provider_reply(json.dumps(PROPOSAL)))
    assert claude(message).refund_requested and len(calls) == 2


def test_bounded_timeout(message, transport):
    calls = transport(httpx.ReadTimeout("marker"), httpx.ReadTimeout("marker"))
    with pytest.raises(TimeoutError, match="Model timed out"):
        claude(message)
    assert len(calls) == 2


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="not a message"),
    httpx.Response(200, json={}),
    httpx.Response(200, json={"type": "message", "content": "wrong shape"}),
])
def test_corrupt_http_envelope_degrades_safely(message, transport, response):
    transport(response)
    with pytest.raises(ModelUnavailable, match="provider_unavailable"):
        claude(message)


@pytest.mark.parametrize("status", [401, 403, 429])
def test_do_not_retry_auth_or_rate_limits(status, message, transport):
    calls = transport(httpx.Response(status, json={"error": "secret-marker"}))
    with pytest.raises(ModelUnavailable, match="^provider_unavailable$"):
        claude(message)
    assert len(calls) == 1


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_do_not_accept_partial_or_refused_results(stop, message, transport):
    calls = transport(provider_reply(json.dumps(PROPOSAL), stop))
    with pytest.raises(ModelUnavailable, match="incomplete_output"):
        claude(message)
    assert len(calls) == 1


def test_changed_text_invalidates_review(ticket):
    ticket.body += " Additional details."
    with pytest.raises(ModelUnavailable, match="unreviewed_input"):
        reviewed_input(ticket, FIXTURES / "reviewed_inputs.json")
