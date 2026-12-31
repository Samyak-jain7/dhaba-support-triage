"""File-backed SQLite ledger for completed triage decisions and simulated refunds."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from .policy import Decision
from .replies import compose_response
from .schemas import Refund, Ticket, TriageResponse


class TicketConflict(Exception):
    status_code = 409


class StorageUnavailable(Exception):
    status_code = 503


@dataclass(frozen=True)
class RunInfo:
    execution_mode: str
    model_version: str
    prompt_version: str
    policy_version: str


_SCHEMA = """
CREATE TABLE IF NOT EXISTS triage_decisions (
    ticket_id TEXT PRIMARY KEY NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    model_version TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    escalation_reasons TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS refund_actions (
    refund_id TEXT PRIMARY KEY NOT NULL,
    purchase_id TEXT NOT NULL UNIQUE,
    ticket_id TEXT NOT NULL UNIQUE REFERENCES triage_decisions(ticket_id),
    amount_inr INTEGER NOT NULL CHECK (typeof(amount_inr) = 'integer' AND amount_inr > 0),
    reason_code TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def _fingerprint(ticket: Ticket) -> str:
    payload = json.dumps(ticket.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def _lookup(db: sqlite3.Connection, ticket_id: str, fingerprint: str) -> TriageResponse | None:
    row = db.execute(
        "SELECT request_hash, response_json FROM triage_decisions WHERE ticket_id = ?",
        (ticket_id,),
    ).fetchone()
    if row is None:
        return None
    if row[0] != fingerprint:
        raise TicketConflict("Ticket ID already used with different input")
    return TriageResponse.model_validate_json(row[1])


class Store:
    def __init__(self, path: Path, *, timeout: float = 1.0):
        self._uri = path.resolve().as_uri()
        self._timeout = timeout
        with self._connect(create=True) as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _connect(self, *, create: bool = False):
        # Never silently recreate a missing ledger in the middle of a request.
        uri = self._uri + ("?mode=rwc" if create else "?mode=rw")
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=self._timeout)) as db:
                db.execute("PRAGMA foreign_keys = ON")
                yield db
        except (sqlite3.Error, ValidationError, OverflowError):
            raise StorageUnavailable("Decision storage unavailable") from None

    def lookup(self, ticket: Ticket) -> TriageResponse | None:
        with self._connect() as db:
            return _lookup(db, ticket.id, _fingerprint(ticket))

    def save(
        self, ticket: Ticket, decision: Decision, run: RunInfo, *, acknowledgement: str = ""
    ) -> TriageResponse:
        fingerprint = _fingerprint(ticket)
        committing = False
        try:
            with self._connect() as db:
                # Serialize the recheck and both inserts. Closing rolls back unfinished writes.
                db.execute("BEGIN IMMEDIATE")
                prior = _lookup(db, ticket.id, fingerprint)
                if prior is not None:
                    return prior

                if decision.purchase_id is not None and db.execute(
                    "SELECT 1 FROM refund_actions WHERE purchase_id = ?", (decision.purchase_id,)
                ).fetchone():
                    decision = replace(
                        decision, purchase_id=None,
                        refund=Refund(approved=False, amount_inr=0, reason="already_refunded"),
                    )

                response = compose_response(decision, acknowledgement=acknowledgement)
                db.execute(
                    """INSERT INTO triage_decisions
                       (ticket_id, request_hash, response_json, policy_version, model_version,
                        prompt_version, execution_mode, escalation_reasons)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (ticket.id, fingerprint, response.model_dump_json(), run.policy_version,
                     run.model_version, run.prompt_version, run.execution_mode,
                     json.dumps(decision.review_reasons)),
                )
                if response.refund.approved:
                    db.execute(
                        """INSERT INTO refund_actions
                           (refund_id, purchase_id, ticket_id, amount_inr, reason_code)
                           VALUES (?, ?, ?, ?, ?)""",
                        (uuid4().hex, decision.purchase_id, ticket.id, response.refund.amount_inr,
                         response.refund.reason),
                    )
                committing = True
                db.commit()
                return response
        except StorageUnavailable:
            if committing:
                # An error reporting COMMIT can arrive after the change became durable.
                prior = self.lookup(ticket)
                if prior is not None:
                    return prior
            raise
