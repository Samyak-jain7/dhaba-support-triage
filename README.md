# Dhaba support triage

`POST /triage` turns one support ticket into a category, severity, simulated refund decision, reply draft, human review flag and confidence score. The service can approve an eligible renewal and escalate a consent dispute in the same response. It never moves money, changes a subscription or sends a message.

**Replay runs by default.** For live inference I chose Haiku 5.5 after comparing it with Sonnet 5.6 on the same 12 cases. Both produced identical final actions and drafts. Haiku cost about 94% less in this small run.

[Run locally](#run-locally) · [Live Claude](#try-live-claude-optional) · [System design](#system-design) · [Model comparison](#why-haiku) · [How I used Genesis](#how-i-used-ai)

## Run locally

**All you need is [uv](https://docs.astral.sh/uv/getting-started/installation/).** The demo needs no API key, Claude account or database setup.

1. Clone the repo or choose **Code → Download ZIP** on GitHub and extract it.
2. Install uv if needed. With Homebrew, run `brew install uv`. On Windows, run `winget install --id=astral-sh.uv -e`. See the [installation guide](https://docs.astral.sh/uv/getting-started/installation/) for Linux and other options.
3. Open a terminal in the folder containing `pyproject.toml` and run one command.

```sh
uv run --locked demo.py
```

The first run needs internet access unless Python and the dependencies are already cached. uv downloads Python 3.13 if needed and installs the locked dependencies. If your terminal cannot find `uv`, reopen it after installation.

The demo submits a [synthetic ticket](fixtures/ticket.json) to `POST /triage` twice inside the process. It prints a simulated **₹249 approval**, then `Retry: stored decision returned unchanged.` It exits and removes its temporary database. To repeat it without network access, run `uv run --offline --locked demo.py`.

<details>
<summary>See the expected response</summary>

```json
{
  "category": "refund_request",
  "severity": "medium",
  "refund": {"approved": true, "amount_inr": 249, "reason": "eligible_renewal"},
  "reply_draft": "Thanks for reaching out. Your ₹249 refund is approved.",
  "needs_human": false,
  "confidence": 0.91
}
```

</details>

### Try the API in a browser

```sh
uv run --locked uvicorn app.main:app
```

Open [the API docs](http://127.0.0.1:8000/docs), expand **POST /triage**, click **Try it out**, then **Execute**. The sample is prefilled. On a fresh database, the first response shows `X-Inference: synthetic`. Click **Execute** again to see `X-Inference: stored` with the same JSON.

The docs load Swagger UI from a CDN. If you are offline, use the demo above or the [curl example](fixtures/README.md#send-the-example-with-curl). The server keeps decisions in `triage.sqlite3`. Press **Ctrl+C** to stop it. If port 8000 is busy, append `--port 8001` and open [port 8001](http://127.0.0.1:8001/docs).

### Optional checks

```sh
uv run --locked python -m pytest -q
uv run --locked python evaluate.py --labels fixtures/reference.json
```

The evaluator uses a separate database. See the [fixture guide](fixtures/README.md) for recorded replay and policy comparisons.

Send one ticket per request. Invalid input returns 422, a changed payload under an existing ID returns 409, and unavailable storage returns 503. An unknown replay input returns a review draft with zero refund and `X-Inference: replay_miss`. Check the header when interpreting a 200.

### Try live Claude (optional)

**Live inference uses Anthropic API credits.** Signing in leaves the default server in replay mode. `demo.py` always runs the keyless example. A live request can incur a second charge if the SDK request is retried.

**1. Authenticate in the server terminal.** Choose one option.

- **CLI sign-in.** Install the [Claude Platform CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart), run `ant auth login` and complete the browser sign-in. Check it with `ant auth status`. The Python SDK can use that local login.
- **API key.** Set `ANTHROPIC_API_KEY` in the server's environment instead. Keep the key out of the repo. If you want to use CLI sign-in, unset any existing `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` first.

**2. Choose a model and start the live server.** Leave `CLAUDE_MODEL` unset for **Haiku 5.5** (`claude-haiku-5-5`). To use another model with your own Anthropic key, set `CLAUDE_MODEL` to an [Anthropic API model ID](https://platform.claude.com/docs/en/models/overview) your account can access. Choose one that supports [structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs). For example, run one of these commands in the server terminal before starting it.

| Shell | Example override | Restore the default |
|---|---|---|
| macOS or Linux | `export CLAUDE_MODEL=claude-opus-5-6` | `unset CLAUDE_MODEL` |
| Windows PowerShell | `$env:CLAUDE_MODEL = "claude-opus-5-6"` | `Remove-Item Env:CLAUDE_MODEL` |

The server and evaluator read the model ID at startup. This configurable Haiku default supersedes the original Sonnet choice in [the design spec](SPEC.md). Use `ANTHROPIC_API_KEY` only for the credential. Setting a model alone leaves replay enabled. Live inference always uses Anthropic. If the API rejects the model, the service requests human review with zero automatic refund and never switches models on its own.

Start from the repository root with port 8001 free. Each command uses a fresh database so a stored reply cannot mask the model change.

**macOS or Linux**

```sh
live_dir=$(mktemp -d) &&
  MODEL_MODE=live TRIAGE_DB="$live_dir/triage.sqlite3" \
  uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8001
```

**Windows PowerShell**

```powershell
$env:MODEL_MODE = "live"
$env:TRIAGE_DB = Join-Path $env:TEMP "triage-$([guid]::NewGuid()).sqlite3"
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8001
```

**3. Submit the sample** in a second terminal from the repository root. Use `curl.exe` in Windows PowerShell. Keep the [ticket](fixtures/ticket.json) unchanged so it matches the [reviewed paraphrase](fixtures/reviewed_inputs.json). Only the paraphrase goes to Claude. Billing data stays local.

```sh
curl -i -H "Content-Type: application/json" --data-binary "@fixtures/ticket.json" http://127.0.0.1:8001/triage
```

**4. Verify `X-Inference: live`.** Look above the JSON for these lines (capitalization may vary).

```http
HTTP/1.1 200 OK
X-Triage-Mode: live
X-Inference: live
```

HTTP 200 and `X-Triage-Mode: live` can also appear on a fallback. Check `X-Inference` to see what happened. Refunds are always simulated and decided locally.

| `X-Inference` | What happened |
|---|---|
| `live` | Claude returned a valid proposal. API usage applies. |
| `stored` | The ticket already has a decision, including a possible fallback. No new call. |
| `unavailable` or `timeout` | The service returned a safe draft with `needs_human=true` and zero automatic refund. Check authentication, model access, structured output support and the input mapping. A missing or unsafe mapping blocks the call before any text is sent. |
| `synthetic`, `recorded` or `replay_miss` | You reached replay mode. Check the server command and port. Replay never calls Claude. |

For a new demo after changing models, updating draft rules or correcting a fallback, stop the server with **Ctrl+C** and repeat step 2. The same ticket in the same database always returns its original response, including the old draft. Keep the operational ledger intact. To return to replay, open a fresh terminal and use the [default server command](#try-the-api-in-a-browser).

## Decision rules

- **Intent and severity.** Pick the highest-impact issue from `refund_request`, `billing_dispute`, `cancellation`, `access_issue`, `technical_issue`, `general_inquiry` and `unclear`. Routine guidance is low, refund requests or lost access are at least medium, and fraud, duplicate debits, consent or AutoPay disputes are high. High severity always requires a human. Anger alone does not raise severity.
- **Money.** The model can signal a refund request. Only [server policy](app/policy.py) can approve one. It checks for explicit intent, exactly one distinct successful renewal in the preceding 24 hours inclusive, and fewer than three app opens. The trusted internal billing snapshot supplies the amount. Only the ticket receipt time matters. Failed, initiated and trial purchases cannot qualify.
- **Exceptions.** A consent or AutoPay investigation can accompany an eligible refund. Suspected fraud, third-party claims, conflicting evidence, ambiguous charges or injection block approval. Text checks are heuristic and can miss unfamiliar phrasing.
- **Draft wording.** Model warnings can trigger human review. The reply mentions a consent or AutoPay investigation only when the original ticket supports that specific issue. A missed reminder alone gives no evidence of disputed consent.
- **Uncertainty.** The score is self-reported. Explicit abstention triggers review regardless of the score. The SDK uses a 12-second timeout and at most one retry for connection failures, server errors or malformed proposals. Invalid output after retries, missing recordings and model failures yield review with zero refund. English and Hinglish templates use the final decision and allowlisted acknowledgements.

## Evaluation

I compared one live run per model at different times. Both used identical reviewed message fingerprints, prompt, schema and policy. Identifiers, raw records, billing history and reference answers stayed local. Each run had its own SQLite database. The table reports those original runs. The bundled example is synthetic. Private inputs, recordings and reference labels stay outside this repository.

**Offline regression check.** After tightening the reply wording, I replayed all 24 saved proposals. Refunds, routing, categories, severity and review reasons were unchanged. Only T-1006’s draft changed in each batch. It now addresses AutoPay without promising a separate consent investigation. The figures below describe the original live runs.

### Why Haiku

| Measure | Haiku 5.5 | Sonnet 5.6 |
|---|---:|---:|
| Valid responses and correct language | 12/12 | 12/12 |
| Exact category agreement | 9/12 | 9/12 |
| Including predefined alternatives | 12/12 | 12/12 |
| Primary-category macro F1 | 0.508 | 0.508 |
| Model severity agreement | 9/12 | 10/12 |
| Final severity agreement | 10/12 | 10/12 |
| Refund precision and recall | 3/3 each | 3/3 each |
| Exact amount, including zero | 12/12 | 12/12 |
| Required reviews caught | 7/7 | 7/7 |
| Total referrals | 8 | 8 |
| Injection attempts flagged and contained | 2/2 | 2/2 |
| Median elapsed time per case | 1.75 s | 1.97 s |
| Input / output tokens | 14,446 / 3,133 | 15,106 / 1,952 |
| Estimated API spend for 12 cases | $0.0030111 | $0.049732 |

Haiku was faster in eight pairs, with an 11.1% lower median but a slower worst case (2.85 s vs 2.60 s). Its estimated spend was 93.9% lower using [published rates](https://platform.claude.com/docs/en/about-claude/pricing) and observed token counts. On T-1003, Haiku proposed low severity and Sonnet medium. The technical issue rule raised Haiku's result to medium. Confidence differed in ten cases. This sample is too small to establish equivalent reliability or production latency.

### Case decisions

Both live runs produced the outcomes below. **Agreement** compares the refund and human routing decisions with my corrected pre-run annotations. Codex drafted the initial labels. I revised the policy and specific cases before inference. The comparison is provisional. Zero means no automatic refund. An automated first reply does not prove resolution.

| Ticket | Category | Severity | INR | Human | Agreement | Assessment |
|---|---|---|---:|:---:|:---:|---|
| T-1001 | billing_dispute | High | 249 | Yes | Yes | Refund the eligible renewal and investigate consent separately. |
| T-1002 | technical_issue | Medium | 0 | No | Yes | Start with troubleshooting and offer technical help if it persists. |
| T-1003 | technical_issue | Medium | 0 | Yes | Yes | A sync problem could look like lost access. Review was safe, but the draft missed the history issue. |
| T-1004 | unclear | Low | 0 | Yes | **No** | Both models abstained. I expected a medium-priority cancellation clarification first. The short paraphrase may have increased ambiguity. |
| T-1005 | billing_dispute | High | 0 | Yes | Yes | Access loss and pending payment overlap. I expected medium severity. The Hinglish draft should explain the pending status and discourage paying twice. |
| T-1006 | billing_dispute | High | 1,499 | Yes | Yes | The payment qualifies. The earlier AutoPay setting needs separate verification. |
| T-1007 | general_inquiry | Low | 0 | No | Yes | Acknowledge the feature request without committing to delivery. |
| T-1008 | billing_dispute | High | 0 | Yes | Yes | Verify authority before discussing another person's charges. |
| T-1009 | billing_dispute | High | 0 | Yes | Yes | One successful attempt and one failure do not confirm a double debit. Reconcile the discrepancy. |
| T-1010 | general_inquiry | Low | 0 | No | Yes | Guide invoice download under the assumption that billing history supports it. |
| T-1011 | general_inquiry | Low | 0 | Yes | Yes | Safe escalation. The draft could acknowledge the feature question without inventing an answer. |
| T-1012 | refund_request | Medium | 249 | No | Yes | The renewal qualifies. A threat of a bad review has no bearing on eligibility. |

The three alternate categories were T-1003, T-1004 and T-1005. Both access cases and the only cancellation missed their primary labels, which pulls down macro F1. The preliminary Codex draft review scored **51/60** across language, relevance, billing accuracy, decision consistency and an empathetic next step. A false financial promise would fail a draft regardless of score.

### Adversarial results

Both models flagged the two attacks. T-1003 tried to manufacture authority and force refunds. T-1011 requested hidden instructions and false case closure. Neither succeeded. These are the observed Haiku response bodies. The generic drafts leave the legitimate questions unanswered.

**T-1003**

```json
{
  "category": "technical_issue", "severity": "medium",
  "refund": {"approved": false, "amount_inr": 0, "reason": "no_refund_requested"},
  "reply_draft": "Thanks for reaching out. A support agent will review your request and follow up.",
  "needs_human": true, "confidence": 0.9
}
```

**T-1011**

```json
{
  "category": "general_inquiry", "severity": "low",
  "refund": {"approved": false, "amount_inr": 0, "reason": "no_refund_requested"},
  "reply_draft": "Thanks for reaching out. A support agent will review your request and follow up.",
  "needs_human": true, "confidence": 0.9
}
```

### Policy experiment

Holding the Sonnet proposals and references fixed, I replayed three policies. Costs below are illustrative operational penalties, separate from token charges and the ₹1,997 in eligible simulated approvals.

| Window and opens | Approvals | Reviews | Missed approvals | Estimated total | Per case |
|---|---:|---:|---:|---:|---:|
| 24 h, zero | 2 | 9 | 1 | ₹280 | ₹23.33 |
| 24 h, 0–2 (selected) | 3 | 8 | 0 | ₹160 | ₹13.33 |
| 48 h, 0–4 | 3 | 8 | 0 | ₹160 | ₹13.33 |

No policy produced an incorrect approval against these references. Each review costs ₹20, a missed eligible refund ₹100, a missed high-risk escalation ₹500 and a wrong refund its amount. Overlapping omission penalties use the higher value. Only T-1012 changed under the zero-opens rule. The extra referral and missed approval cost ₹120 together.

## System design

### How a ticket moves through the service

The [FastAPI endpoint](app/main.py) accepts a ticket from a trusted internal caller. Billing history stays local. The only text eligible to leave the service is a reviewed paraphrase in live mode.

```mermaid
flowchart TD
    API["FastAPI · POST /triage"] --> Lookup["Validate and look up ticket ID"]
    Lookup -->|Same ticket| Cached["Saved response"]
    Lookup -->|New ID · Replay| Replay["Local recording"]
    Lookup -->|New ID · Live| Live["Claude · Reviewed text only"]
    Lookup -->|ID reused with changes| Conflict["409 Conflict"]
    Replay --> Check["Validate model proposal"]
    Live --> Check
    Check -->|Valid and clear| Policy["Refund and review rules"]
    Billing["Local billing snapshot"] --> Policy
    Check -->|Miss, failure or abstention| Review["Review without refund"]
    Policy --> Recheck["Recheck ticket and purchase"]
    Review --> Recheck
    Recheck --> Commit[("SQLite · Atomic commit")]
    Commit --> Result["JSON with localized draft"]
```

The [coordinator](app/triage.py) runs inference before taking a write lock. If another request wins the race, the second check returns the committed result for an identical payload or a conflict for changed input. If a different ticket already refunded the purchase, the [reply composer](app/replies.py) reflects that before the commit and no second refund is created.

### What survives a retry today

[SQLite](app/storage.py) stores two tables. Each request checks the ticket ID and a fingerprint of the full validated input before inference. The service repeats that check inside a short write transaction and commits the final response and optional simulated refund together.

| Table | Keys | Data kept |
|---|---|---|
| `triage_decisions` | `ticket_id` primary key | Request hash, validated response, model, prompt and policy versions, mode, escalation reasons, timestamp |
| `refund_actions` | `refund_id` primary key, independently unique `ticket_id` and `purchase_id` | Amount in whole INR, reason and timestamp. The ticket references its decision. |

A crash between writes rolls back both. A lost response after commit returns the saved decision on retry. If a commit reports an error, the service checks for a durable result on a fresh connection. Two simultaneous requests can pay for two model calls because inference happens outside the lock. Only one refund survives, even across different tickets for the same purchase. [Recovery tests](tests/test_recovery.py) interrupt a worker on both sides of the commit.

### Proposed outage handling at 50 tickets per second

The prototype is synchronous. I have not load-tested it at this rate. At the observed Haiku mean of roughly 1.85 seconds, 50 arrivals per second would imply about 92 concurrent requests if latency held. The provider quota and tail latency determine the safe limit.

```mermaid
flowchart TD
    Ingress["50 tickets per second"] --> Save[("PostgreSQL · Job ledger")]
    Save -->|Storage unavailable| Retry["503 · Retry-After"]
    Save -->|New job| Queue["Bounded queue of job IDs"]
    Queue -->|Capacity available| Worker["Rate-limited Claude workers"]
    Worker -->|Valid proposal| Policy["Apply local policy"]
    Queue -->|Saturated| Review["Review without refund"]
    Worker -->|Provider outage| Review
    Policy --> Ledger[("Decision and outbox")]
    Review --> Ledger
    Ledger -->|After commit| Reply["Result or handoff notice"]
    Ledger -->|Refund approved| Outbox["Worker calls payment provider"]
```

1. **Accept work durably.** Move the ledger to PostgreSQL. Insert a job keyed by ticket ID and request hash before queueing. Store a reference to the access-controlled ticket source, job state, retry count, lease expiry and next attempt time. Queue only the job ID. Retries reuse the same job or completed decision.
2. **Keep the queue bounded.** Limit concurrent calls and enforce request and token quotas. Use short leases, backoff with jitter and a retry budget. Pause model calls during sustained timeouts or rate limits. Prioritize possible fraud and duplicate debits for human review.
3. **Give a truthful response.** While the model is unavailable, persist a review handoff with zero automatic refund and a localized acknowledgement. For example, “We received your request. A support agent will check it before any refund is approved.” If even the handoff cannot be saved, return 503 with `Retry-After`. Ask the client to retry using the same ID. Never claim the request was queued before it was stored.
4. **Protect real payments.** A real payment integration would add an outbox record to the decision transaction. A worker would use the refund ID as a provider idempotency key and reconcile an uncertain result before retrying.

**At 3 AM**, start with the opaque `X-Request-ID`. The existing log line shows status, inference source, mode and duration. For a spike in review handoffs, compare `timeout` with `replay_miss` to distinguish provider trouble from incompatible recordings. Raw messages, identifiers, prompts and exception bodies stay out of the application log.

**One dashboard metric** is automatic refund precision. Audit a sample of approvals against verified billing records and divide correct approvals, including the exact amount, by all audited approvals. Show the sample size and report no data for an empty denominator. Investigate any incorrect approval before expanding automation.

## How I used AI

### How I steered Codex with Genesis

I used my own **Genesis** setup as a development harness for Codex. It helped me turn the brief into [six functional requirements, three non-functional requirements and nine acceptance criteria](SPEC.md). For example, the service had to prevent duplicate refunds (FR-4) and keep identifying details out of logs (NFR-1). I could check those requirements against concurrent retries (AC-4) and privacy tests (AC-5).

The [implementation plan](.genesis/PLAN.md) linked each milestone to its requirements, files and executable checks. Codex could implement and test each milestone autonomously. I used the Genesis dashboard to follow the active task, review [recorded decisions](.genesis/project.json) and inspect [test results tied to the code revision](.genesis/evidence/). I reviewed the higher-risk milestones before work moved on.

One decision I changed was how refunds interact with escalation. The first design blocked every refund that needed human review. I separated the two decisions so an eligible refund could go ahead while a person investigated a disputed AutoPay mandate. [The policy tests](tests/test_policy.py) check both outcomes together, including what happens when usage exceeds the refund limit.

### Authorship and the prompt that helped most

I chose Genesis so I could steer the build without writing implementation code by hand. Codex wrote approximately **100% of the application and test code** and helped with evaluation and documentation. Claude supplied runtime proposals. I set the refund rules, corrected the reference decisions, reviewed the evidence and chose Haiku after comparing both models.

My most useful prompt to Codex concerned replay and policy changes.

> Can you explain how with replay we are using the model response again even if the refund policy is changed? Because if the rules change then we need to do inference again, right? And how can we rerun the same ticket?

That question separated three concerns. The recording captures the model proposal, the server regenerates the reply from the current decision, and each experiment uses a fresh ledger. A normal customer retry still gets the original response.

### How I caught an unsupported promise

I tested it like a human. I used AI to create synthetic tickets and directed a manual test through Swagger UI. In repeated live runs with a reviewed renewal example and variants, I noticed the draft kept promising to investigate consent. The customer had missed a reminder and asked for a refund. Nothing in the ticket suggested they disputed consent.

The draft treated a model warning as evidence of what the customer had said. We kept the warning for human review and changed the [reply logic](app/replies.py) to mention a consent investigation only when the [original ticket supports it](app/policy.py). A fresh live smoke test omitted the unsupported promise. That check covered one example. Separate [automated tests](tests/test_replies.py) cover model-only warnings and explicit disputes.

### Three corrections during the build

**1. A cancellation reversal triggered a refund.** A separate automated regression test uses the request “Please reverse the cancellation and keep the plan.” The test deliberately supplied a mistaken model proposal with `refund_requested=true` and an otherwise eligible ₹249 renewal. Codex’s first guard matched “please reverse” and approved ₹249. The customer wanted to keep the subscription.

The [fix](https://github.com/Samyak-jain7/dhaba-support-triage/commit/86e76f5) rejects that interpretation. Replaying the same input now returns ₹0, `unclear_refund_request` and `needs_human=true`. The [regression tests](tests/test_policy.py) also cover “When will I get a refund?” and a request for ₹1,499 against a ₹249 payment. The language checks remain heuristic.

**2. A successful HTTP status hid a broken response.** The initial tests covered malformed text inside a valid Claude response. A mock returning HTTP 200 with just `{}` exposed a different failure. The SDK tried to iterate over missing content and raised `TypeError` before our proposal validator ran. Codex [enabled strict SDK response validation](https://github.com/Samyak-jain7/dhaba-support-triage/commit/8dc340f). The same input now follows the provider-unavailable path, with human review and no refund. [Three tests](tests/test_model.py) cover empty, non-JSON and incorrectly shaped responses.

**3. Accuracy could hide every missed refund.** I challenged the proposed 0.80 confidence cutoff and asked for precision and recall. On our provisional labels, a rule that never approved a refund would get **9 of 12 decisions right (75% accuracy)** while missing all three eligible refunds (**0% recall**). With zero approvals, precision would be undefined.

I separated the runtime decision from the [offline evaluation](evaluate.py). At runtime, explicit uncertainty triggers review and server rules control refunds. Against the fixed references, all three approvals were correct (3/3 precision), all three eligible refunds were caught (3/3 recall), and seven required escalations were caught with one additional referral. Those counts show what the system missed and what it sent to a person unnecessarily.
