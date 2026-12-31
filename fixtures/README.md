# Keyless replay example

All examples here are synthetic. The proposal describes the request before billing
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

## Test the HTTP service

Run this in the repository root after installing dependencies.

```sh
MODEL_MODE=replay TRIAGE_DB=demo-replay.sqlite3 uv run --offline --locked uvicorn app.main:app --host 127.0.0.1
```

In another terminal, submit the example twice.

```sh
curl -i http://127.0.0.1:8000/triage -H 'Content-Type: application/json' --data-binary @fixtures/ticket.json
```

Expect HTTP 200 with a simulated ₹249 approval. On a fresh database,
`X-Inference` changes from `synthetic` to `stored` on the second request.
An unknown example returns a review decision with `X-Inference: replay_miss`.
The identifier in `X-Request-ID` is new for every HTTP request.

## Optional live test

Live inference sends the reviewed paraphrase to Anthropic and uses API credits.
Stop the replay server first. With an existing Claude Platform CLI login,
check `ant auth status`. Use `ant auth login` if needed. The Python SDK can
use that local sign-in. Unset any API key and auth token to test CLI credentials.

```sh
env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN MODEL_MODE=live TRIAGE_DB=demo-live.sqlite3 uv run --locked uvicorn app.main:app --host 127.0.0.1
```

Repeat the same curl command. On a fresh database, check for `X-Inference: live`
and inspect the decision. A 200 alone can also indicate a safe fallback.
Redelivery returns the first committed response even after a mode or policy
change. Use a distinct temporary database for each independent experiment.

The example in `reviewed_inputs.json` maps the exact source message fingerprint
to an independently reviewed subject and body. Live inference never forwards
the original ticket on a missing match. For other permitted inputs, supply
`REVIEWED_INPUTS_PATH` pointing to a private mapping with the same format.
Review each paraphrase for identifying details and preserve risk signals.
Pattern checks alone cannot reliably anonymize free text.

For recorded replay, set `MODEL_MODE=replay`, `REPLAY_PATH` to a private JSON
array of records, and `REVIEWED_INPUTS_PATH` to the matching local mapping.
The recording key uses the reviewed text sent to the model. The bundled
synthetic replay uses the synthetic ticket text directly and needs neither file override.

## Score the same example under two policies

Run both commands from the repository root after the locked setup. Neither
uses Claude or the service database.

```sh
uv run --offline --locked python evaluate.py --labels fixtures/reference.json
uv run --offline --locked python evaluate.py --labels fixtures/reference.json --policy conservative
```

Both runs use one synthetic proposal. The standard policy approves the ₹249
renewal. The zero-opens policy refers it for review. The fixed reference still
expects approval, so the second run estimates ₹20 for review plus ₹100 for
the missed automatic approval. A null rate means the denominator was zero.

For a private dataset, pass a ticket object, array or `tickets` wrapper via
`--tickets`. Use `--mode replay --inputs PATH --recordings PATH` with the
reviewed mapping and captured proposals. Add `--labels PATH` to load reference
judgments after triage. Use a new private `--output` directory outside Git for
each run. The output includes per-case observations and, when requested, scores.
Only use `--mode live` with authorization for the reviewed inputs and API cost.
Live runs require `--inputs` and `--output`, and save `recordings.json` for
subsequent replay. Review any partial output before retrying a failed run.
