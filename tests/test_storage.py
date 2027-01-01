import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.policy import decide
from app.schemas import ModelProposal, Ticket
from app.storage import RunInfo, Store, TicketConflict

FIXTURES = Path(__file__).parents[1] / "fixtures"
RUN = RunInfo("synthetic", "synthetic-v1", "triage-v1", "policy-v1")


@pytest.fixture
def ticket():
    return Ticket.model_validate_json((FIXTURES / "ticket.json").read_bytes())


@pytest.fixture
def proposal():
    return ModelProposal.model_validate(json.loads((FIXTURES / "proposals.json").read_bytes())[0]["proposal"])


def test_restart_preserves_decision_and_metadata_without_raw_inputs(tmp_path, ticket, proposal):
    path = tmp_path / "decisions.sqlite"
    store = Store(path)
    assert store.lookup(ticket) is None
    proposal.risks = ["consent_dispute"]
    result = store.save(ticket, decide(ticket, proposal), RUN)
    assert result.needs_human and result.refund.approved
    reordered = Ticket.model_validate(dict(reversed(ticket.model_dump().items())))
    assert Store(path).lookup(reordered) == result
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        row, = db.execute("SELECT * FROM triage_decisions")
        assert row["execution_mode"] == "synthetic"
        assert row["policy_version"] == RUN.policy_version
        assert row["model_version"] == RUN.model_version
        assert row["prompt_version"] == RUN.prompt_version
        assert "consent_dispute" in json.loads(row["escalation_reasons"])
        assert row["created_at"] and len(row["request_hash"]) == 64
        assert ticket.body not in str(dict(row)) and ticket.subject not in str(dict(row))
        assert ticket.purchases[0].id not in str(dict(row))
        action, = db.execute("SELECT * FROM refund_actions")
        assert action["refund_id"] and action["created_at"]
        assert action["amount_inr"] == 249 and action["purchase_id"] == ticket.purchases[0].id
        assert action["ticket_id"] == ticket.id and action["reason_code"] == result.refund.reason


@pytest.mark.parametrize("field", ["body", "amount", "usage"])
def test_changed_payload_conflicts_without_exposing_input(tmp_path, ticket, proposal, field):
    store = Store(tmp_path / "ledger.db")
    first = store.save(ticket, decide(ticket, proposal), RUN)
    changed = ticket.model_copy(deep=True)
    if field == "body":
        changed.body = "private-marker"
    elif field == "amount":
        changed.purchases[0].amount_inr = 1499
    else:
        changed.app_opens_since_renewal = 4
    with pytest.raises(TicketConflict) as error:
        store.lookup(changed)
    assert error.value.status_code == 409 and "private-marker" not in str(error.value)
    with pytest.raises(TicketConflict):
        store.save(changed, decide(changed, proposal), RUN)
    assert store.lookup(ticket) == first


def test_duplicate_purchase_keeps_escalation_and_original_action(tmp_path, ticket, proposal):
    path = tmp_path / "ledger.db"
    store = Store(path)
    first = store.save(ticket, decide(ticket, proposal), RUN)
    second = ticket.model_copy(update={
        "id": "another-ticket", "body": "I disabled AutoPay. Please refund this renewal."
    })
    proposal.risks = ["autopay_dispute"]
    duplicate = store.save(second, decide(second, proposal), RUN)
    assert duplicate.needs_human and "AutoPay" in duplicate.reply_draft
    assert duplicate.refund.reason == "already_refunded" and duplicate.refund.amount_inr == 0
    assert "already approved" in duplicate.reply_draft
    assert store.lookup(second) == duplicate and store.lookup(ticket) == first
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT ticket_id FROM refund_actions").fetchall() == [(ticket.id,)]


def test_database_rejects_duplicate_or_orphan_actions(tmp_path, ticket, proposal):
    path = tmp_path / "ledger.db"
    store = Store(path)
    store.save(ticket, decide(ticket, proposal), RUN)
    other = ticket.model_copy(update={"id": "other"})
    store.save(other, decide(other, None), RUN)
    with store._connect() as db:
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        for payment, target, amount, constraint in [
            ("fresh", ticket.id, 249, "ticket_id"),
            (ticket.purchases[0].id, other.id, 249, "purchase_id"),
            ("fresh", "nonexistent", 249, "FOREIGN KEY"),
            ("fresh", other.id, 0, "CHECK"),
            ("fresh", other.id, 1.5, "CHECK"),
        ]:
            with pytest.raises(sqlite3.IntegrityError, match=constraint):
                db.execute(
                    """INSERT INTO refund_actions
                       (refund_id, purchase_id, ticket_id, amount_inr, reason_code)
                       VALUES ('fresh-id', ?, ?, ?, 'test')""",
                    (payment, target, amount),
                )
