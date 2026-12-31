import json

import pytest

from app import model
from app.schemas import ModelProposal
from app.storage import TicketConflict
from evaluate import FIXTURES, evaluate, read_tickets


@pytest.fixture
def ticket():
    return read_tickets(FIXTURES / "ticket.json")[0]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(model, "claude", lambda *_: pytest.fail("Unexpected provider call"))


def test_policy_comparison_is_isolated_and_retries_do_not_count_twice(tmp_path, ticket, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TRIAGE_DB", str(tmp_path / "operational.db"))
    a = evaluate([ticket, ticket])
    b = evaluate([ticket], policy="conservative")
    assert a["deliveries"] == 2 and len(a["cases"]) == a["refund_actions"] == 1
    assert a["sources"] == b["sources"] == {"synthetic": 1}
    assert a["cases"][0]["proposal"] == b["cases"][0]["proposal"]
    assert a["cases"][0]["response"]["refund"]["approved"]
    assert b["cases"][0]["response"]["needs_human"] and b["refund_actions"] == 0
    assert not list(tmp_path.iterdir())


def test_different_input_under_same_ticket_id_is_rejected(ticket):
    with pytest.raises(TicketConflict):
        evaluate([ticket, ticket.model_copy(update={"body": "Changed text"})])


def test_preflight_prevents_partial_live_calls(tmp_path, ticket):
    with pytest.raises(model.ModelUnavailable):
        evaluate([ticket, ticket.model_copy(update={"body": "Never reviewed"})], mode="live",
                 inputs=FIXTURES / "reviewed_inputs.json", output=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_fake_live_capture_can_be_replayed_without_inference(tmp_path, ticket, monkeypatch):
    calls = []
    output = tmp_path / "run"
    inputs = FIXTURES / "reviewed_inputs.json"

    def fake(message):
        calls.append(message)
        record, = json.loads((FIXTURES / "proposals.json").read_bytes())
        return ModelProposal.model_validate(record["proposal"])

    monkeypatch.setattr(model, "claude", fake)
    live = evaluate([ticket, ticket], mode="live", inputs=inputs, output=output)
    assert live["sources"] == {"live": 1}
    assert json.loads((output / "observations.json").read_bytes()) == live
    replayed = evaluate([ticket], mode="replay", inputs=inputs,
                        recordings=output / "recordings.json")
    assert replayed["sources"] == {"recorded": 1}
    assert replayed["cases"][0]["response"] == live["cases"][0]["response"]
    assert len(calls) == 1 and ticket.body != calls[0].body
    with pytest.raises(FileExistsError):
        evaluate([ticket], mode="live", inputs=inputs, output=output)
    assert len(calls) == 1


def test_replay_miss_is_not_model_evidence(ticket, tmp_path):
    report = evaluate([ticket], mode="replay", inputs=FIXTURES / "reviewed_inputs.json",
                      recordings=tmp_path / "missing.json")
    case, = report["cases"]
    assert case["source"] == "fallback" and case["proposal"] is None
    assert "replay_miss" in case["review_reasons"]
    assert case["response"]["needs_human"] and report["refund_actions"] == 0
