import asyncio
import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from app import model
from app.main import create_app
from app.schemas import ModelInput, ModelProposal, Ticket


FIXTURES = Path(__file__).parents[1] / "fixtures"
MARKER = "private-marker-987654321"


@pytest.fixture
def ticket():
    raw = json.loads((FIXTURES / "ticket.json").read_bytes())
    raw["id"] = MARKER
    raw["purchases"][0]["id"] = "payment-" + MARKER
    raw["subject"] = "Request from " + MARKER
    raw["body"] = f"Please refund my plan. Contact {MARKER}@example.org"
    return raw


def send(api, **kwargs):
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://local"
        ) as client:
            return await client.post(
                "/triage", headers={"X-Request-ID": MARKER}, params={"q": MARKER}, **kwargs
            )
    return asyncio.run(run())


def reviewed_file(tmp_path, ticket, body):
    message = ModelInput(subject=ticket["subject"], body=ticket["body"])
    digest = model.replay_key(message, model.MODEL).input_sha256
    path = tmp_path / "reviewed.json"
    path.write_text(json.dumps({digest: {"subject": "Plan renewal", "body": body}}))
    return path


@pytest.mark.parametrize("unsafe", [
    "Contact help@example.org", "Use 98765 43210", "Visit https://example.org",
    "Account 27ABCDE1234F1Z5", MARKER, "payment-" + MARKER,
])
def test_obvious_identifiers_in_reviewed_text_fail_closed(tmp_path, ticket, unsafe):
    path = reviewed_file(tmp_path, ticket, unsafe)
    with pytest.raises(model.ModelUnavailable, match="unsafe_input"):
        model.reviewed_input(Ticket.model_validate(ticket), path)


def test_unreviewed_ticket_never_leaves_machine(tmp_path, ticket, monkeypatch):
    monkeypatch.setattr(model, "claude", lambda *_: pytest.fail("Unexpected live call"))
    api = create_app(mode="live", database=tmp_path / "private.db")
    response = send(api, json=ticket)
    assert response.headers["X-Inference"] == "unavailable"
    assert response.json()["needs_human"] and response.json()["refund"]["amount_inr"] == 0


def test_validation_and_conflict_logs_exclude_customer_data(tmp_path, ticket, caplog):
    caplog.set_level(logging.DEBUG)
    api = create_app(database=tmp_path / "private.db")
    for payload, status in [
        (ticket, 200), (ticket | {"body": "changed"}, 409),
        (ticket | {MARKER: True}, 422), (ticket | {"received_at": MARKER}, 422),
    ]:
        r = send(api, json=payload)
        assert r.status_code == status and MARKER not in r.text
        assert MARKER not in r.headers["X-Request-ID"]
        assert r.headers["X-Request-ID"] in caplog.text
    malformed = send(api, content='{"body":"' + MARKER)
    assert malformed.status_code == 422 and MARKER not in malformed.text
    assert MARKER not in caplog.text
    assert "inference=replay_miss" in caplog.text and "status=409" in caplog.text


@pytest.mark.parametrize("fault", ["provider", "unexpected", "unsafe_ack"])
def test_provider_errors_and_model_text_are_private(tmp_path, ticket, caplog, monkeypatch, fault):
    caplog.set_level(logging.DEBUG)
    db = tmp_path / "private.db"
    reviewed = reviewed_file(tmp_path, ticket, "My subscription renewed. I want a refund.")
    api = create_app(mode="live", database=db, reviewed_inputs=reviewed)
    calls = []

    def fake(message):
        calls.append(message)
        assert MARKER not in message.model_dump_json()
        logging.getLogger("anthropic._base_client").debug("request body %s", MARKER)
        if fault == "provider":
            raise model.ModelUnavailable(MARKER)
        if fault == "unexpected":
            raise RuntimeError(MARKER)
        record, = json.loads((FIXTURES / "proposals.json").read_bytes())
        return ModelProposal.model_validate(record["proposal"] | {"acknowledgement": MARKER})

    monkeypatch.setattr(model, "claude", fake)
    r = send(api, json=ticket)
    assert len(calls) == 1
    assert r.status_code == (500 if fault == "unexpected" else 200)
    assert MARKER not in r.text and MARKER not in caplog.text
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("SELECT escalation_reasons, response_json FROM triage_decisions").fetchall()
    assert MARKER not in str(rows)
    if fault == "provider":
        assert r.json()["needs_human"] and r.json()["refund"]["amount_inr"] == 0
    elif fault == "unexpected":
        assert rows == []
    else:
        assert r.json()["refund"]["approved"]
