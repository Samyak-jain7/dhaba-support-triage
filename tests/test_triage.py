import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from pathlib import Path
from threading import Barrier

import pytest

from app.policy import decide
from app.replay import ReplayKey, ReplayMiss, replay
from app.schemas import ModelInput, ModelProposal, Ticket
from app.storage import RunInfo, Store, TicketConflict
from app.triage import triage

FIXTURES = Path(__file__).parents[1] / "fixtures"
RUN = RunInfo("synthetic", "synthetic-v1", "triage-v1", "policy-v1")


@pytest.fixture
def ticket():
    return Ticket.model_validate_json((FIXTURES / "ticket.json").read_bytes())


@pytest.fixture
def proposal(ticket):
    key = ReplayKey.for_input(
        ModelInput(subject=ticket.subject, body=ticket.body),
        model_version=RUN.model_version, prompt_version=RUN.prompt_version,
        schema_version="proposal-v1",
    )
    return replay(FIXTURES / "proposals.json", key).proposal


def unexpected_call():
    pytest.fail("A committed retry or conflicting ticket must skip inference")


def test_committed_response_survives_policy_change_and_restart(tmp_path, ticket, proposal):
    path = tmp_path / "operational.db"
    first = triage(ticket, Store(path), infer=lambda: proposal, run=RUN)
    assert first.refund.approved
    strict = partial(decide, max_opens=1)
    changed = RunInfo("synthetic", RUN.model_version, RUN.prompt_version, "policy-v2")
    assert triage(ticket, Store(path), infer=unexpected_call, run=changed, policy=strict) == first
    other = ticket.model_copy(update={"body": "Unrelated text"})
    with pytest.raises(TicketConflict):
        triage(other, Store(path), infer=unexpected_call, run=RUN)


def test_evaluations_can_reuse_a_proposal_without_sharing_state(tmp_path, ticket, proposal):
    operational = Store(tmp_path / "operational.db")
    relaxed = Store(tmp_path / "relaxed.db")
    strict = Store(tmp_path / "strict.db")
    approved = triage(ticket, relaxed, infer=lambda: proposal, run=RUN)
    assert triage(ticket, relaxed, infer=unexpected_call, run=RUN) == approved
    reviewed = triage(
        ticket, strict, infer=lambda: proposal, policy=partial(decide, max_opens=1),
        run=RunInfo("synthetic", RUN.model_version, RUN.prompt_version, "policy-v2"),
    )
    assert approved.refund.approved and "approved" in approved.reply_draft
    assert reviewed.needs_human and not reviewed.refund.approved
    assert "approved" not in reviewed.reply_draft
    assert operational.lookup(ticket) is None


@pytest.mark.parametrize("reason", ["replay_miss", "model_timeout", "invalid_proposal"])
def test_failure_is_a_stable_review_decision(tmp_path, ticket, reason):
    path = tmp_path / "fallback.db"

    def unavailable():
        if reason == "replay_miss":
            raise ReplayMiss("private-marker")
        if reason == "model_timeout":
            raise TimeoutError("private-marker")
        return ModelProposal.model_validate_json('{"refund":"private-marker"}')

    response = triage(ticket, Store(path), infer=unavailable, run=RUN)
    assert response.needs_human and response.refund.amount_inr == 0
    assert triage(ticket, Store(path), infer=unexpected_call, run=RUN) == response
    with closing(sqlite3.connect(path)) as db:
        reasons, stored = db.execute(
            "SELECT escalation_reasons, response_json FROM triage_decisions"
        ).fetchone()
        assert reason in json.loads(reasons)
        assert "private-marker" not in stored + reasons
        assert db.execute("SELECT COUNT(*) FROM refund_actions").fetchone() == (0,)


@pytest.mark.parametrize("race", ["identical", "same_purchase", "changed_body"])
def test_concurrent_writers_recheck_after_inference(tmp_path, ticket, proposal, race):
    path = tmp_path / "race.db"
    store = Store(path)
    barrier = Barrier(4, timeout=5)

    def send(index):
        request = ticket.model_copy()
        if race == "same_purchase":
            request.id = f"request-{index}"
        elif race == "changed_body":
            request.body += f" Reference {index}."

        def infer():
            # All workers have seen an empty ledger. Their proposals differ.
            barrier.wait()
            return proposal.model_copy(update={"confidence": index / 4})

        try:
            return triage(request, store, infer=infer, run=RUN)
        except TicketConflict:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(send, range(4)))
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM refund_actions").fetchone() == (1,)
        count, = db.execute("SELECT COUNT(*) FROM triage_decisions").fetchone()
    if race == "identical":
        assert count == 1 and results == [store.lookup(ticket)] * 4
    elif race == "changed_body":
        assert count == 1 and results.count(None) == 3
    else:
        assert count == 4
        assert sum(r.refund.approved for r in results) == 1
        assert sum(r.refund.reason == "already_refunded" for r in results) == 3


def test_slow_inference_does_not_hold_the_write_lock(tmp_path, ticket, proposal):
    store = Store(tmp_path / "lock.db", timeout=0.1)
    other = ticket.model_copy(update={"id": "other"})

    def infer():
        assert triage(other, store, infer=lambda: proposal, run=RUN).refund.approved
        return proposal

    assert triage(ticket, store, infer=infer, run=RUN).refund.reason == "already_refunded"
