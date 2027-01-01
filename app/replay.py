"""Offline lookup of proposals. A miss must never initiate a live request."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from .schemas import Contract, ModelInput, ModelProposal, Text


class ReplayKey(Contract, frozen=True):
    model_version: Text
    prompt_version: Text
    schema_version: Text
    input_sha256: str = Field(pattern="^[0-9a-f]{64}$")

    @classmethod
    def for_input(
        cls, message: ModelInput, *, model_version: str, prompt_version: str, schema_version: str
    ) -> "ReplayKey":
        """Fingerprint the exact sanitized user message, independent of billing policy."""
        return cls(
            model_version=model_version,
            prompt_version=prompt_version,
            schema_version=schema_version,
            input_sha256=sha256(message.model_dump_json().encode("utf-8")).hexdigest(),
        )


RecordSource = Literal["recorded", "synthetic"]


class ReplayRecord(Contract):
    key: ReplayKey
    source: RecordSource
    proposal: ModelProposal


class ReplayMiss(LookupError):
    """The caller must route to review with zero refund and report the miss."""


def replay(path: Path, key: ReplayKey, *, expected_source: RecordSource | None = None) -> ReplayRecord:
    """Read a small local JSON array and reject missing or ambiguous matches."""
    try:
        records = json.loads(path.read_bytes())
    except (OSError, ValueError):
        raise ReplayMiss("Recording file unavailable or invalid") from None

    if not isinstance(records, list):
        raise ReplayMiss("Expected an array of recordings")
    expected = key.model_dump()
    matches = [r for r in records if isinstance(r, dict) and r.get("key") == expected]
    if len(matches) != 1:
        raise ReplayMiss("Expected exactly one matching recording")
    try:
        record = ReplayRecord.model_validate(matches[0])
    except ValidationError:
        raise ReplayMiss("Invalid recorded proposal") from None
    if expected_source is not None and record.source != expected_source:
        raise ReplayMiss("Proposal source does not match replay mode")
    return record
