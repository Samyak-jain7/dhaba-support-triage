import json
import socket
from pathlib import Path

import pytest

from app.replay import ReplayKey, ReplayMiss, replay
from app.schemas import ModelInput, Ticket

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
RECORDINGS = FIXTURES / "proposals.json"
VERSIONS = {
    "model_version": "synthetic-v1",
    "prompt_version": "triage-v1",
    "schema_version": "proposal-v1",
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("Network access"))


@pytest.fixture
def message():
    ticket = Ticket.model_validate_json((FIXTURES / "ticket.json").read_bytes())
    return ModelInput(subject=ticket.subject, body=ticket.body)


def test_fixture_replays_only_the_intermediate_proposal(message):
    key = ReplayKey.for_input(message, **VERSIONS)
    record = replay(RECORDINGS, key)
    assert record.source == "synthetic"
    assert record.proposal.category == "refund_request"
    assert record.proposal.refund_requested
    assert record == replay(RECORDINGS, key)
    assert not {"refund", "needs_human", "reply_draft"} & record.proposal.model_dump().keys()
    assert message.body not in key.model_dump_json()


def test_offline_lookup_selects_only_the_matching_model(tmp_path, message):
    records = json.loads(RECORDINGS.read_bytes())
    # Synthetic stand-in for a separate model version in the same file.
    key = ReplayKey.for_input(message, **(VERSIONS | {"model_version": "test-model"}))
    records.append(dict(key=key.model_dump(), source="recorded", proposal=records[0]["proposal"]))
    path = tmp_path / "replay.json"
    path.write_text(json.dumps(records))
    result = replay(path, key)
    assert result.source == "recorded" and result.key == key


@pytest.mark.parametrize("field", ["subject", "body", *VERSIONS])
def test_incompatible_recording_is_a_miss(message, field):
    versions = VERSIONS.copy()
    if field in versions:
        versions[field] += "-changed"
    else:
        message = message.model_copy(update={field: "Different message"})
    with pytest.raises(ReplayMiss):
        replay(RECORDINGS, ReplayKey.for_input(message, **versions))


@pytest.mark.parametrize("contents", [None, "", "{", "{}", "[]", "[null]"])
def test_unavailable_or_unusable_file_is_a_miss(tmp_path, message, contents):
    path = tmp_path / "absent.json"
    if contents is not None:
        path.write_text(contents)
    with pytest.raises(ReplayMiss):
        replay(path, ReplayKey.for_input(message, **VERSIONS))


def test_reject_duplicate_keys_and_invalid_matches(tmp_path, message):
    key = ReplayKey.for_input(message, **VERSIONS)
    (record,) = json.loads(RECORDINGS.read_bytes())
    path = tmp_path / "replay.json"
    for records in (
        [record, record],
        [{**record, "source": "live"}],
        [{**record, "proposal": {**record["proposal"], "refund": "unsafe-marker"}}],
    ):
        path.write_text(json.dumps(records))
        with pytest.raises(ReplayMiss) as exc:
            replay(path, key)
        assert "unsafe-marker" not in str(exc.value)
