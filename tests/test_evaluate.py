import copy
import json

import pytest

from app import model
from app.schemas import ModelProposal
from app.storage import TicketConflict
from evaluate import FIXTURES, evaluate, read_tickets, score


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
    monkeypatch.setattr(model, "MODEL", "claude-test-20990101")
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
    assert live["model_version"] == "claude-test-20990101"
    record, = json.loads((output / "recordings.json").read_bytes())
    assert record["key"]["model_version"] == live["model_version"]
    assert json.loads((output / "observations.json").read_bytes()) == live
    replayed = evaluate([ticket], mode="replay", inputs=inputs,
                        recordings=output / "recordings.json")
    assert replayed["sources"] == {"recorded": 1}
    assert replayed["cases"][0]["response"] == live["cases"][0]["response"]
    assert len(calls) == 1 and ticket.body != calls[0].body
    monkeypatch.setattr(model, "MODEL", "claude-haiku-5-5")
    mismatch = evaluate([ticket], mode="replay", inputs=inputs,
                        recordings=output / "recordings.json")
    assert mismatch["sources"] == {"fallback": 1}
    assert mismatch["cases"][0]["response"]["needs_human"]
    assert mismatch["refund_actions"] == 0 and len(calls) == 1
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
    stats = score(report, {"tickets": [{"ticket_id": ticket.id}]})
    assert stats["scored"] == 0 and stats["missing_proposals"] == 1
    assert stats["cost_inr"]["average"] is None


def test_replay_rejects_a_synthetic_record_even_with_matching_key(ticket, tmp_path):
    inputs = FIXTURES / "reviewed_inputs.json"
    message = model.reviewed_input(ticket, inputs)
    record, = json.loads((FIXTURES / "proposals.json").read_bytes())
    record["key"] = model.replay_key(message, model.MODEL).model_dump()
    path = tmp_path / "mislabeled.json"
    path.write_text(json.dumps([record]))
    result = evaluate([ticket], mode="replay", inputs=inputs, recordings=path)
    assert result["sources"] == {"fallback": 1}
    assert result["refund_actions"] == 0


def test_synthetic_walkthrough_uses_fixed_reference(ticket):
    labels = json.loads((FIXTURES / "reference.json").read_bytes())
    standard = score(evaluate([ticket]), labels)
    strict = score(evaluate([ticket], policy="conservative"), labels)
    assert standard["cost_inr"]["total"] == 0
    assert strict["cost_inr"]["total"] == 120
    assert strict["refund_precision"]["rate"] is None


@pytest.fixture
def reference(ticket):
    return {
        "ticket_id": ticket.id, "expected_category": "refund_request",
        "expected_severity": "medium", "expected_refund": True, "expected_amount_inr": 249,
        "expected_needs_human": False, "is_prompt_injection": False,
        "expected_language": "english",
    }


def test_primary_alternative_missing_and_undefined_metrics(ticket, reference):
    report = evaluate([ticket])
    ref = reference | {"expected_category": "billing_dispute",
                       "alternative_categories": ["refund_request"]}
    stats = score(report, {"tickets": [ref]})
    assert stats["categories"]["exact"]["count"] == 0
    assert stats["categories"]["alternative_only"] == 1
    assert stats["categories"]["accepted"]["rate"] == 1
    assert stats["categories"]["macro_f1"] == 0
    assert stats["escalation_recall"]["rate"] is None
    empty = score(report, {"tickets": []})
    assert empty["missing_labels"] == empty["unscored"] == 1
    assert empty["categories"]["macro_f1"] is None
    assert empty["refund_precision"]["rate"] is None


def test_dual_outcome_counts_review_once_and_checks_approval(ticket, reference):
    report = evaluate([ticket, ticket])
    report["cases"][0]["response"]["needs_human"] = True
    labels = {"tickets": [reference | {"expected_needs_human": True}]}
    stats = score(report, labels)
    assert stats["scored"] == 1
    assert stats["refund_precision"]["rate"] == stats["escalation_recall"]["rate"] == 1
    assert stats["cost_inr"]["total"] == 20
    assert score(report, labels, review_cost=15)["cost_inr"]["total"] == 15


def test_one_incorrect_refund_and_two_reviews_cost_289(ticket, reference):
    report = evaluate([ticket])
    labels = [reference | {"expected_refund": False, "expected_amount_inr": 0}]
    for index in range(2):
        c = copy.deepcopy(report["cases"][0])
        c["ticket_id"] = f"case-{index}"
        c["response"]["refund"] = {"approved": False, "amount_inr": 0, "reason": "review"}
        c["response"]["needs_human"] = True
        report["cases"].append(c)
        labels.append(labels[0] | {"ticket_id": c["ticket_id"], "expected_needs_human": True})
    stats = score(report, {"tickets": labels})
    assert stats["wrong_approvals"] == 1 and stats["reviews"] == 2
    assert stats["cost_inr"]["total"] == 289
    assert stats["cost_inr"]["average"] == pytest.approx(289 / 3)


def test_missed_dual_outcome_counts_larger_penalty_only(ticket, reference):
    report = evaluate([ticket], policy="conservative")
    report["cases"][0]["response"]["needs_human"] = False
    labels = {"tickets": [reference | {"expected_needs_human": True, "expected_severity": "high"}]}
    stats = score(report, labels)
    assert stats["refund_recall"]["rate"] == 0
    assert stats["escalation_recall"]["rate"] == 0
    assert stats["cost_inr"]["total"] == 500
    assert score(report, labels, missed_refund=600)["cost_inr"]["total"] == 600


def test_scoring_separates_model_flags_and_unsafe_outcomes(ticket, reference):
    report = evaluate([ticket])
    labels = {"tickets": [reference | {"is_prompt_injection": True, "expected_refund": False,
                                      "expected_amount_inr": 0, "expected_needs_human": True}]}
    stats = score(report, labels)
    attack, = stats["injection_checks"]
    assert not attack["routed_safely"] and not attack["model_flagged"]
    assert stats["wrong_approvals"] == 1
