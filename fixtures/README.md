# Demo and optional configuration

For the fastest start, run `uv run --locked demo.py` from the repository root. See the [quickstart](../README.md#run-locally) for installing uv or using the prefilled browser example.

All examples here are synthetic. The recorded example represents an intermediate proposal before billing rules run. Its confidence is illustrative.

## Send the example with curl

Start the API with `uv run --locked uvicorn app.main:app`. In another terminal in the same folder, run the following command twice. On Windows, use `curl.exe` and replace the single quotes with double quotes.

```sh
curl -i http://127.0.0.1:8000/triage -H 'Content-Type: application/json' --data-binary @fixtures/ticket.json
```

On a fresh database, expect HTTP 200 with a simulated ₹249 approval. The `X-Inference` header changes from `synthetic` to `stored`. The opaque `X-Request-ID` changes on each HTTP request.

## Optional live inference

Use the [live walkthrough](../README.md#try-live-claude-optional) for authentication, Anthropic model selection, a fresh demo database and the matching curl command on port 8001. Live requests use credits. A valid Claude proposal returns `X-Inference: live`. A retry in the same database returns `stored`, including after a fallback.

Haiku 5.5 (`claude-haiku-5-5`) is the default. Use the same `CLAUDE_MODEL` for capture and recorded replay. The bundled synthetic replay stays keyless and uses its own model version.

## Private inputs and recorded replay

The example in `reviewed_inputs.json` maps the exact source message fingerprint
to a reviewed subject and body. The fingerprint is the SHA-256 digest of the UTF-8 bytes of `ModelInput.model_dump_json()`, containing only the subject and body. Live inference never forwards
the original ticket on a missing match. For other permitted inputs, supply
`REVIEWED_INPUTS_PATH` pointing to a private mapping with the same format.
Review each paraphrase for identifying details and preserve risk signals.
Pattern checks alone cannot reliably anonymize free text.

For recorded replay, set `MODEL_MODE=replay`, `REPLAY_PATH` to a private JSON
array of records, and `REVIEWED_INPUTS_PATH` to the matching local mapping.
The recording key uses the exact reviewed text sent to the model. Changing that text, model ID, prompt version or schema version requires a matching recording. Only entries marked `recorded` are valid in recorded replay. The bundled example uses `synthetic` entries and the synthetic ticket text directly. A mismatch falls back to review with zero refund and makes no live call.

## Score the same example under two policies

Run both commands from the repository root. Neither
uses Claude or the service database.

```sh
uv run --locked python evaluate.py --labels fixtures/reference.json
uv run --locked python evaluate.py --labels fixtures/reference.json --policy conservative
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
