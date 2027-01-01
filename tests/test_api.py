import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app import model
from app.main import create_app
from app.schemas import ModelProposal, Ticket, TriageResponse

FIXTURES = Path(__file__).parents[1] / "fixtures"
TICKET = json.loads((FIXTURES / "ticket.json").read_bytes())


def post(app, ticket=TICKET):
    async def request():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.post("/triage", json=ticket)

    return asyncio.run(request())


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(model, "claude", lambda *_: pytest.fail("Unexpected provider call"))


def test_default_is_keyless_and_retry_uses_stored_decision(tmp_path):
    db = tmp_path / "demo.db"
    response = post(create_app(database=db))
    assert response.status_code == 200
    assert response.headers["X-Triage-Mode"] == "replay"
    assert response.headers["X-Inference"] == "synthetic"
    parsed = TriageResponse.model_validate(response.json())
    assert parsed.refund.approved and parsed.refund.amount_inr == 249
    retry = post(create_app(database=db, mode="live"))
    assert retry.json() == response.json() and retry.headers["X-Inference"] == "stored"
    assert retry.headers["X-Request-ID"] != response.headers["X-Request-ID"]


@pytest.mark.parametrize("payload", [
    [], {"tickets": [TICKET]}, TICKET | {"app_opens_since_renewal": -1},
    TICKET | {"mode": "live"}, TICKET | {"purchases": [{"status": "invalid"}]},
])
def test_rejects_bad_input_before_opening_store(tmp_path, payload):
    db = tmp_path / "invalid.db"
    assert post(create_app(database=db), payload).status_code == 422
    assert not db.exists()


def test_conflict_and_duplicate_purchase(tmp_path):
    api = create_app(database=tmp_path / "ledger.db")
    assert post(api).json()["refund"]["approved"]
    conflict = post(api, TICKET | {"body": "other request"})
    assert conflict.status_code == 409 and conflict.headers["X-Inference"] == "none"
    other = post(api, TICKET | {"id": "retry-as-another-ticket"})
    assert other.json()["refund"]["reason"] == "already_refunded"
    assert other.json()["refund"]["amount_inr"] == 0


def test_unavailable_storage_returns_sanitized_error(tmp_path):
    response = post(create_app(database=tmp_path / "missing" / "private-path.db"))
    assert response.status_code == 503
    assert response.json() == {"detail": "Decision storage unavailable"}


@pytest.mark.parametrize("recordings", [None, FIXTURES / "proposals.json"])
def test_miss_never_calls_live_provider(tmp_path, recordings):
    api = create_app(database=tmp_path / "demo.db", recordings=recordings)
    response = post(api, TICKET | {"subject": "New question"})
    assert response.headers["X-Inference"] == "replay_miss"
    assert response.json()["needs_human"] and response.json()["refund"]["amount_inr"] == 0


@pytest.mark.parametrize("source", ["recorded", "synthetic"])
def test_replay_recorded_proposal_with_approved_input(tmp_path, source):
    message = model.reviewed_input(
        Ticket.model_validate(TICKET), FIXTURES / "reviewed_inputs.json"
    )
    record, = json.loads((FIXTURES / "proposals.json").read_bytes())
    record.update(key=model.replay_key(message, model.MODEL).model_dump(), source=source)
    path = tmp_path / "records.json"
    path.write_text(json.dumps([record]))
    response = post(create_app(database=tmp_path / "demo.db", recordings=path))
    if source == "recorded":
        assert response.headers["X-Inference"] == "recorded"
        assert response.json()["refund"]["approved"]
    else:
        assert response.headers["X-Inference"] == "replay_miss"
        assert response.json()["needs_human"] and response.json()["refund"]["amount_inr"] == 0


def test_login_alone_does_not_select_live_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only")
    assert post(create_app(database=tmp_path / "demo.db")).headers["X-Inference"] == "synthetic"
    with pytest.raises(ValueError):
        create_app(mode="auto")


def test_explicit_live_uses_only_reviewed_input_and_avoids_repeat_calls(tmp_path, monkeypatch):
    calls = []

    def fake(message):
        calls.append(message)
        return ModelProposal.model_validate(json.loads((FIXTURES / "proposals.json").read_bytes())[0]["proposal"])

    monkeypatch.setattr(model, "claude", fake)
    api = create_app(mode="live", database=tmp_path / "live.db")
    response = post(api)
    assert response.status_code == 200 and response.headers["X-Inference"] == "live"
    assert response.json()["refund"]["approved"] and post(api).json() == response.json()
    assert len(calls) == 1 and calls[0].body != TICKET["body"]


@pytest.mark.parametrize("error", [TimeoutError("marker"), model.ModelUnavailable("provider_unavailable")])
def test_live_failure_returns_safe_durable_response(tmp_path, monkeypatch, error):
    def fail(_):
        raise error

    monkeypatch.setattr(model, "claude", fail)
    api = create_app(mode="live", database=tmp_path / "live.db")
    r = post(api)
    assert r.status_code == 200 and r.json()["needs_human"]
    assert not r.json()["refund"]["approved"] and "marker" not in r.text
    assert post(api).headers["X-Inference"] == "stored"


def test_reviewed_sample_keeps_model_only_consent_flag_internal(tmp_path, monkeypatch):
    calls = []

    def fake(message):
        calls.append(message)
        proposal = json.loads((FIXTURES / "proposals.json").read_bytes())[0]["proposal"]
        return ModelProposal.model_validate(proposal | {"risks": ["consent_dispute"]})

    monkeypatch.setattr(model, "claude", fake)
    api = create_app(mode="live", database=tmp_path / "demo.db")
    first = post(api)
    result = first.json()
    assert first.headers["X-Inference"] == "live"
    assert result["needs_human"] and result["refund"]["approved"]
    assert "consent" not in result["reply_draft"].lower()
    assert post(api).json() == result and len(calls) == 1
    assert calls[0].body != TICKET["body"]
    assert "unexpected" not in calls[0].subject.lower()
    changed = post(api, TICKET | {"id": "different", "body": "Unreviewed text"})
    assert changed.headers["X-Inference"] == "unavailable"
    assert changed.json()["needs_human"] and not changed.json()["refund"]["approved"]
    assert len(calls) == 1
