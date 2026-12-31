import json
import multiprocessing
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from app.schemas import ModelProposal, Ticket
from app.storage import RunInfo, StorageUnavailable, Store
from app.triage import triage

RUN = RunInfo("synthetic", "synthetic-v1", "triage-v1", "policy-v1")


def example():
    fixtures = Path(__file__).parents[1] / "fixtures"
    ticket = Ticket.model_validate_json((fixtures / "ticket.json").read_bytes())
    record, = json.loads((fixtures / "proposals.json").read_bytes())
    return ticket, ModelProposal.model_validate(record["proposal"])


def ledger(path):
    with closing(sqlite3.connect(path)) as db:
        decisions = db.execute("SELECT response_json FROM triage_decisions").fetchall()
        actions = db.execute("SELECT refund_id FROM refund_actions").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        return decisions, actions


def crash_worker(path, before_action):
    """Exit the child without cleanup, either between inserts or before delivery."""
    ticket, proposal = example()
    store = Store(path)
    connect = sqlite3.connect

    def interrupted_connection(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.create_function("interrupt_worker", 0, lambda: os._exit(41))
        db.execute("""
            CREATE TEMP TRIGGER interrupt_before_action BEFORE INSERT ON refund_actions
            WHEN EXISTS(SELECT 1 FROM triage_decisions WHERE ticket_id = NEW.ticket_id)
            BEGIN SELECT interrupt_worker(); END
        """)
        return db

    if before_action:
        with patch("app.storage.sqlite3.connect", interrupted_connection):
            triage(ticket, store, infer=lambda: proposal, run=RUN)
    else:
        triage(ticket, store, infer=lambda: proposal, run=RUN)
        os._exit(42)


@pytest.mark.parametrize("before_action", [True, False])
def test_process_death_and_redelivery(tmp_path, before_action):
    path = tmp_path / "restart.sqlite"
    worker = multiprocessing.get_context("spawn").Process(
        target=crash_worker, args=(path, before_action)
    )
    worker.start()
    worker.join(timeout=10)
    if worker.is_alive():
        worker.kill()
        worker.join()
        pytest.fail("Crash simulation timed out")
    assert worker.exitcode == (41 if before_action else 42)
    before = ledger(path)
    if before_action:
        assert before == ([], [])
    else:
        assert len(before[0]) == len(before[1]) == 1

    ticket, proposal = example()

    def infer():
        assert before_action, "Lost response must recover the committed result"
        return proposal

    result = triage(ticket, Store(path), infer=infer, run=RUN)
    decisions, actions = ledger(path)
    assert result.refund.approved and decisions == [(result.model_dump_json(),)]
    assert len(actions) == 1
    if not before_action:
        assert (decisions, actions) == before


@pytest.mark.parametrize("committed", [False, True])
def test_ambiguous_commit_checks_durable_result_on_fresh_connection(tmp_path, committed):
    path = tmp_path / "ambiguous.db"
    store = Store(path)
    ticket, proposal = example()
    connect = sqlite3.connect
    commits = []

    class UncertainCommit(sqlite3.Connection):
        def commit(self):
            commits.append(1)
            if committed:
                super().commit()
            raise sqlite3.OperationalError("private-storage-marker")

    def faulty_connect(*args, **kwargs):
        return connect(*args, **kwargs, factory=UncertainCommit)

    with patch("app.storage.sqlite3.connect", faulty_connect):
        if committed:
            result = triage(ticket, store, infer=lambda: proposal, run=RUN)
            assert result.refund.approved and store.lookup(ticket) == result
        else:
            with pytest.raises(StorageUnavailable) as error:
                triage(ticket, store, infer=lambda: proposal, run=RUN)
            assert error.value.status_code == 503
            assert "private-storage-marker" not in str(error.value)
    assert len(commits) == 1
    before = ledger(path)
    if not committed:
        assert before == ([], [])
    assert triage(ticket, store, infer=lambda: proposal, run=RUN).refund.approved
    decisions, actions = ledger(path)
    assert len(decisions) == len(actions) == 1
    if committed:
        assert before == (decisions, actions)


def test_write_lock_times_out_safely_and_later_retry_succeeds(tmp_path):
    path = tmp_path / "locked.db"
    store = Store(path, timeout=0.02)
    ticket, proposal = example()
    with closing(sqlite3.connect(path)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(StorageUnavailable) as error:
            triage(ticket, store, infer=lambda: proposal, run=RUN)
        assert error.value.status_code == 503
    assert ledger(path) == ([], [])
    assert triage(ticket, store, infer=lambda: proposal, run=RUN).refund.approved


def test_missing_ledger_does_not_reset_deduplication(tmp_path):
    path = tmp_path / "missing.db"
    store = Store(path)
    ticket, proposal = example()
    triage(ticket, store, infer=lambda: proposal, run=RUN)
    path.rename(tmp_path / "moved.db")
    with pytest.raises(StorageUnavailable) as error:
        triage(ticket, store, infer=lambda: pytest.fail("storage is down"), run=RUN)
    assert error.value.status_code == 503 and not path.exists()
