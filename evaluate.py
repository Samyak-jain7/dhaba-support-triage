"""Evaluate triage in a fresh ledger. Default to the bundled synthetic example."""

import argparse
import json
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic

from app import model
from app.logging_config import configure_logging
from app.policy import decide
from app.replay import ReplayRecord, replay
from app.schemas import ModelInput, Ticket
from app.storage import RunInfo, StorageUnavailable, Store, TicketConflict
from app.triage import triage

FIXTURES = Path(__file__).resolve().parent / "fixtures"
POLICIES = {"standard": (24, 2), "conservative": (24, 0), "lenient": (48, 4)}


def write_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def read_tickets(path):
    data = json.loads(path.read_bytes())
    if isinstance(data, dict):
        data = data.get("tickets", [data])
    if not isinstance(data, list) or not data:
        raise ValueError("Expected tickets")
    return [Ticket.model_validate(item) for item in data]


def evaluate(tickets, *, mode="synthetic", policy="standard", inputs=None, recordings=None,
             output=None):
    """One independent run. No reference answers enter this function."""
    configure_logging()
    if mode not in {"live", "replay", "synthetic"} or policy not in POLICIES:
        raise ValueError("Invalid evaluation settings")
    if mode == "live" and (inputs is None or output is None or policy != "standard"):
        raise ValueError("Live runs require reviewed inputs, a new output folder and standard policy")
    if mode == "replay" and (inputs is None or recordings is None):
        raise ValueError("Recorded replay requires both local files")
    version = "synthetic-v1" if mode == "synthetic" else model.MODEL
    run = RunInfo(mode, version, model.PROMPT_VERSION, policy + "-v1")
    hours, opens = POLICIES[policy]
    rules = partial(decide, window=timedelta(hours=hours), max_opens=opens)
    # Preflight every live input before spending anything. Replay can report individual misses.
    approved = [model.reviewed_input(t, inputs) for t in tickets] if mode == "live" else []
    if output is not None:
        output.mkdir(mode=0o700, exist_ok=False)
    report = {
        "started_at": datetime.now(UTC).isoformat(), **asdict(run),
        "schema_version": model.SCHEMA_VERSION, "deliveries": len(tickets), "cases": [],
    }
    captured = {}
    with tempfile.TemporaryDirectory(prefix="triage-eval-") as temp:
        db = Path(temp) / "isolated.db"
        store = Store(db)
        seen = set()
        for i, ticket in enumerate(tickets):
            observation = {"ticket_id": ticket.id, "source": "fallback", "proposal": None}

            def infer():
                if mode == "live":
                    key = model.replay_key(approved[i], version)
                    if key not in captured:
                        proposal = model.claude(approved[i])
                        captured[key] = ReplayRecord(key=key, source="recorded", proposal=proposal)
                        write_json(output / "recordings.json", [
                            r.model_dump(mode="json") for r in captured.values()
                        ])
                        observation["source"] = "live"
                    else:
                        observation["source"] = "reused"
                    record = captured[key]
                else:
                    if mode == "synthetic":
                        message = ModelInput(subject=ticket.subject, body=ticket.body)
                    else:
                        message = model.reviewed_input(ticket, inputs)
                    record = replay(recordings or FIXTURES / "proposals.json",
                                    model.replay_key(message, version))
                    observation["source"] = record.source
                observation["proposal"] = record.proposal.model_dump(exclude={"acknowledgement"})
                return record.proposal

            start = monotonic()
            response = triage(ticket, store, infer=infer, run=run, policy=rules)
            if ticket.id in seen:
                continue  # Triage still checks the fingerprint and returns the stored decision.
            seen.add(ticket.id)
            observation["elapsed_ms"] = round((monotonic() - start) * 1000, 1)
            observation["response"] = response.model_dump(mode="json")
            with closing(sqlite3.connect(db)) as conn:
                reasons, = conn.execute(
                    "SELECT escalation_reasons FROM triage_decisions WHERE ticket_id = ?", (ticket.id,)
                ).fetchone()
            observation["review_reasons"] = json.loads(reasons)
            report["cases"].append(observation)
            if output is not None:
                write_json(output / "observations.json", report)
        with closing(sqlite3.connect(db)) as conn:
            report["refund_actions"] = conn.execute("SELECT count(*) FROM refund_actions").fetchone()[0]
    report["sources"] = dict(Counter(c["source"] for c in report["cases"]))
    if output is not None:
        write_json(output / "observations.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tickets", type=Path, default=FIXTURES / "ticket.json")
    parser.add_argument("--mode", choices=["synthetic", "replay", "live"], default="synthetic")
    parser.add_argument("--policy", choices=POLICIES, default="standard")
    parser.add_argument("--inputs", type=Path, help="Private reviewed text mapping")
    parser.add_argument("--recordings", type=Path, help="Replay records")
    parser.add_argument("--output", type=Path, help="New private run directory")
    args = parser.parse_args()
    try:
        report = evaluate(read_tickets(args.tickets), mode=args.mode, policy=args.policy,
                          inputs=args.inputs, recordings=args.recordings, output=args.output)
    except (OSError, ValueError, TicketConflict, StorageUnavailable, model.ModelUnavailable):
        parser.error("Check ticket format, reviewed inputs, recording path and unused output folder")
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}))


if __name__ == "__main__":
    main()
