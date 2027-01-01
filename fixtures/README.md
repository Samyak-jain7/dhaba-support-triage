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

Live requests use Anthropic credits. Exit the replay server first. Authenticate with [`ant auth login`](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart) or a locally configured `ANTHROPIC_API_KEY`. Keep credentials outside the repository.

**macOS or Linux**

```sh
MODEL_MODE=live TRIAGE_DB=haiku.sqlite3 uv run --locked uvicorn app.main:app
```

**Windows PowerShell**

```powershell
$env:MODEL_MODE = "live"
$env:TRIAGE_DB = "haiku.sqlite3"
uv run --locked uvicorn app.main:app
```

Use the curl example above. For a fresh request, `X-Inference: live` confirms the live path. A 200 alone can also indicate a safe fallback. In PowerShell, close that terminal after the live test so its settings don't carry over.

Haiku 5.5 is the live default, superseding the original Sonnet choice in the [design spec](../SPEC.md). To compare Sonnet, set `CLAUDE_MODEL=claude-sonnet-5-6` and `TRIAGE_DB=sonnet.sqlite3` in the server environment before starting it. `CLAUDE_MODEL` also selects the recorded replay and evaluation model. Switching models does not invalidate a stored decision, so use a distinct database for each comparison.

## Private inputs and recorded replay

The example in `reviewed_inputs.json` maps the exact source message fingerprint
to a reviewed subject and body. The fingerprint is the SHA-256 digest of the UTF-8 bytes of `ModelInput.model_dump_json()`, containing only the subject and body. Live inference never forwards
the original ticket on a missing match. For other permitted inputs, supply
`REVIEWED_INPUTS_PATH` pointing to a private mapping with the same format.
Review each paraphrase for identifying details and preserve risk signals.
Pattern checks alone cannot reliably anonymize free text.

For recorded replay, set `MODEL_MODE=replay`, `REPLAY_PATH` to a private JSON
array of records, and `REVIEWED_INPUTS_PATH` to the matching local mapping.
The recording key uses the reviewed text sent to the model. The bundled
synthetic replay uses the synthetic ticket text directly and needs neither file override.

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
