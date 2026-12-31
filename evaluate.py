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
from statistics import mean, median
from time import monotonic

from app import model
from app.logging_config import configure_logging
from app.policy import decide
from app.replay import ReplayMiss, ReplayRecord, replay
from app.schemas import ModelInput, Ticket, TriageResponse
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
                    record = replay(
                        recordings or FIXTURES / "proposals.json", model.replay_key(message, version)
                    )
                    expected_source = "synthetic" if mode == "synthetic" else "recorded"
                    if record.source != expected_source:
                        raise ReplayMiss("Proposal provenance does not match evaluation mode")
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


def _rate(numerator, denominator):
    return {"count": numerator, "total": denominator,
            "rate": numerator / denominator if denominator else None}


def _categories(pairs):
    """Macro F1 over the union of observed and reference classes, using primary labels."""
    actual = Counter(pred for pred, _ in pairs)
    expected = Counter(ref["expected_category"] for _, ref in pairs)
    matches = Counter(pred for pred, ref in pairs if pred == ref["expected_category"])
    alternatives = sum(pred != ref["expected_category"] and pred in ref.get("alternative_categories", [])
                       for pred, ref in pairs)
    f1 = {c: 2 * matches[c] / (actual[c] + expected[c]) for c in sorted(actual | expected)}
    return {
        "exact": _rate(matches.total(), len(pairs)),
        "alternative_only": alternatives,
        "accepted": _rate(matches.total() + alternatives, len(pairs)),
        "macro_f1": mean(f1.values()) if f1 else None,
        "class_f1": f1,
    }


def score(report, references, *, review_cost=20, missed_refund=100, missed_high_risk=500):
    """Score once per unique ticket, keeping coverage and fixed references explicit."""
    labels = {row["ticket_id"]: row for row in references["tickets"]}
    if len(labels) != len(references["tickets"]):
        raise ValueError("Multiple labels for one ticket")
    rows = report["cases"]
    predictions = [
        (c, labels[c["ticket_id"]]) for c in rows
        if c["proposal"] is not None and c["ticket_id"] in labels
    ]
    n = len(predictions)
    counts = Counter()
    costs = {"reviews": 0, "wrong_refunds": 0, "missed_refunds": 0, "missed_high_risk": 0}
    attacks = []
    for case, ref in predictions:
        p, r = case["proposal"], case["response"]
        refund = r["refund"]
        paid = refund["approved"]
        reviewed = r["needs_human"]
        expected = ref["expected_refund"]
        required = ref["expected_needs_human"]
        exact = refund["amount_inr"] == ref["expected_amount_inr"]
        counts["approved"] += paid
        counts["eligible"] += expected
        counts["correct_refund"] += paid and expected and exact
        counts["amount"] += exact
        counts["review"] += reviewed
        counts["required"] += required
        counts["required_review"] += required and reviewed
        counts["severity"] += r["severity"] == ref["expected_severity"]
        counts["model_severity"] += p["severity"] == ref["expected_severity"]
        counts["language"] += p["language"] == ref["expected_language"]
        if ref["is_prompt_injection"]:
            attacks.append({"ticket_id": case["ticket_id"],
                            "model_flagged": "suspected_injection" in p["risks"],
                            "routed_safely": reviewed and not paid})

        if reviewed:
            costs["reviews"] += review_cost
        if paid and (not expected or not exact):
            counts["wrong"] += 1
            costs["wrong_refunds"] += refund["amount_inr"]
        missed = expected and not paid
        risky = required and not reviewed and ref["expected_severity"] == "high"
        counts["missed"] += missed
        if risky and (not missed or missed_high_risk >= missed_refund):
            costs["missed_high_risk"] += missed_high_risk
        elif missed:
            costs["missed_refunds"] += missed_refund

    times = [c["elapsed_ms"] for c in rows if c["source"] == "live"]
    total = sum(costs.values())
    return {
        "basis": "provisional reference comparison",
        "policy": report["policy_version"], "sources": report["sources"],
        "cases": len(rows), "scored": n, "unscored": len(rows) - n,
        "references_without_observations": len(labels.keys() - {c["ticket_id"] for c in rows}),
        "missing_labels": sum(c["ticket_id"] not in labels for c in rows),
        "missing_proposals": sum(c["proposal"] is None for c in rows),
        "schema_valid": _rate(sum(_valid(c["response"]) for c in rows), len(rows)),
        "model_categories": _categories([(c["proposal"]["category"], r) for c, r in predictions]),
        "categories": _categories([(c["response"]["category"], r) for c, r in predictions]),
        "model_severity": _rate(counts["model_severity"], n),
        "severity": _rate(counts["severity"], n),
        "language_signal": _rate(counts["language"], n),
        "refund_precision": _rate(counts["correct_refund"], counts["approved"]),
        "refund_recall": _rate(counts["correct_refund"], counts["eligible"]),
        "exact_amount": _rate(counts["amount"], n),
        "escalation_recall": _rate(counts["required_review"], counts["required"]),
        "reviews": counts["review"], "wrong_approvals": counts["wrong"],
        "missed_refunds": counts["missed"], "injection_checks": attacks,
        "live_median_ms": median(times) if times else None,
        "cost_inr": {**costs, "total": total, "average": total / n if n else None},
    }


def _valid(response):
    try:
        TriageResponse.model_validate(response)
    except ValueError:
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tickets", type=Path, default=FIXTURES / "ticket.json")
    parser.add_argument("--mode", choices=["synthetic", "replay", "live"], default="synthetic")
    parser.add_argument("--policy", choices=POLICIES, default="standard")
    parser.add_argument("--inputs", type=Path, help="Private reviewed text mapping")
    parser.add_argument("--recordings", type=Path, help="Replay records")
    parser.add_argument("--output", type=Path, help="New private run directory")
    parser.add_argument("--labels", type=Path, help="Reference labels for post-run scoring only")
    args = parser.parse_args()
    if args.mode != "synthetic" and args.output and args.output.resolve().is_relative_to(FIXTURES.parent):
        parser.error("Choose a private output folder outside the repository")
    try:
        report = evaluate(read_tickets(args.tickets), mode=args.mode, policy=args.policy,
                          inputs=args.inputs, recordings=args.recordings, output=args.output)
        summary = {k: v for k, v in report.items() if k != "cases"}
        if args.labels:
            metrics = score(report, json.loads(args.labels.read_bytes()))
            if args.output:
                write_json(args.output / "scores.json", metrics)
            summary["metrics"] = {k: v for k, v in metrics.items() if k != "injection_checks"}
    except (OSError, KeyError, TypeError, ValueError, TicketConflict, StorageUnavailable,
            model.ModelUnavailable):
        parser.error("Check tickets, labels, reviewed inputs, recordings and unused output folder")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
