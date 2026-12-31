# Keyless replay example

Both files are synthetic. The proposal describes the request before billing
rules run. Its confidence is illustrative. No live model produced this example.

From the repository root, run `uv sync --locked` once. Then try the lookup offline.

```sh
uv run --offline --locked python - <<'PY'
from pathlib import Path
from app.schemas import ModelInput, Ticket
from app.replay import ReplayKey, replay

ticket = Ticket.model_validate_json(Path("fixtures/ticket.json").read_bytes())
message = ModelInput(subject=ticket.subject, body=ticket.body)
key = ReplayKey.for_input(
    message, model_version="synthetic-v1",
    prompt_version="triage-v1", schema_version="proposal-v1",
)
record = replay(Path("fixtures/proposals.json"), key)
print(record.source, record.proposal.category)
PY
```

Expected output is `synthetic refund_request`. Changing any version or the
message causes a `ReplayMiss`. The fingerprint covers the exact UTF-8 bytes
of `ModelInput.model_dump_json()`. Billing history, usage and policy settings
stay outside this message. Store private recordings outside the repository.
