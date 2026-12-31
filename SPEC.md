# Product specification — Dhaba support triage

Backend track, five-hour exercise. Genesis records the current phase and approvals.

## Problem

Support agents need a usable first response even when a model fails, a customer disputes a charge, or the same request arrives twice. A fluent reply must never substitute for billing evidence.

## Users

Support agents review the draft and resolve exceptions. Customers receive a response in their language. The evaluator needs a reproducible, keyless run on a clean machine.

## Responsibilities and review

Codex owns all implementation, tests, evaluation tooling and documentation, including the refund policy function. Samyak reviews progress and evidence in the Genesis dashboard, sets direction and makes acceptance decisions. No hand-written implementation is assigned to Samyak. Keep incremental local commits and an accurate private record of prompts, mistakes, corrections and contributions.

Propel asks for a hand-written example. Disclose that none was written by the candidate if that remains the case. Describe actual steering decisions separately, such as separating refund approval from consent review. Do not claim steering as code authorship.

## Functional requirements

- FR-1: Accept one ticket at `POST /triage` with `id`, `received_at`, `subject`, `body`, `purchases` and `app_opens_since_renewal`. Each purchase carries `id`, `type`, `amount_inr`, `status` and `at`. Allow empty purchase history. Reject malformed input with a sanitized 4xx response.
- FR-2: Return validated JSON with `category`, `severity`, `refund` (decision, amount in INR and reason), `reply_draft`, `needs_human` and `confidence` in [0, 1]. Document the category and severity scales. Match the ticket’s language, English or Hinglish.
- FR-3: Claude proposes a policy-independent classification and acknowledgement. Validate the proposal and treat customer instructions as untrusted input. Python composes the final draft from the actual decision. On model failure, invalid output or low confidence, fall back to a safe draft with human review and no automatic refund.
- FR-4: Server-side rules determine refund eligibility and amount from trusted billing evidence independently of the human routing decision. A renewal can be initiated, failed or successful. Never treat an unpaid purchase as a charge. Atomically enforce at most one simulated refund per ticket ID and at most one per purchase ID, including concurrent requests.
- FR-5: Default to deterministic, keyless replay. Offer explicit live Claude inference. Accept a caller-supplied local file for evaluation. Use an isolated database for each evaluation run and label the source of every proposal.
- FR-6: Include setup instructions, the 12-ticket evaluation, backend design and AI-use disclosure in the README.

### Classification and severity (FR-2)

Return one primary category. For overlapping intents, prioritize the issue with the greatest potential harm and acknowledge the other requests in the draft. For example, a disputed double debit takes priority over a cancellation request. Track suspected prompt injection separately as an internal risk flag.

| Category | Customer need |
| --- | --- |
| `refund_request` | Get a payment refunded |
| `billing_dispute` | Investigate an unauthorized, duplicate or unexplained charge |
| `cancellation` | Stop a subscription or future renewals |
| `access_issue` | Restore access or activate a paid plan |
| `technical_issue` | Resolve an app malfunction |
| `general_inquiry` | Get an invoice, settings guidance or other routine information |
| `unclear` | Clarify an intent that cannot be determined reliably |

The model proposes severity. Server-side rules enforce minimum severity based on impact, independently of confidence. Anger alone does not raise severity.

- `high` covers renewal consent disputes, disputed AutoPay mandates, suspected fraud, unauthorized or duplicate debits and account compromise. These risks override a lower model rating.
- `medium` covers ordinary refund requests, lost paid access and significant service disruption.
- `low` covers routine assistance with limited immediate impact.

### Independent refund and escalation decisions (FR-3, FR-4)

Return the numeric `confidence` as a self-reported classification score. It has no fixed cutoff and cannot authorize a refund. Require the model to explicitly indicate when it cannot determine the intent reliably. This is the low-confidence signal. A recognized cancellation intent with a missing detail can use the bounded clarification below. Missing or invalid uncertainty information triggers validation fallback.

The server evaluates two questions independently. Record the reason for each decision. Neither the primary category nor `needs_human` alone determines the refund outcome.

- **Does the customer need a human?** Set `needs_human=true` for model failure, invalid output, abstention, unclear intent, suspected injection, high severity, conflicting evidence, refund requests outside policy and cancellations requiring account changes.
- **Can this specific payment be refunded automatically?** Require a clear refund request and all billing, time, usage and duplicate checks below. Model failure, invalid output, abstention, suspected injection, suspected fraud, account compromise, third-party claims and uncertainty about the payment or refund target block automatic approval.
- **Separate follow-up.** When a customer requests reversal of an eligible renewal and disputes consent to that renewal or reports disabling AutoPay, approve the simulated refund and separately escalate the consent or mandate issue. Set high severity and `needs_human=true`. A customer who recognizes the trial but disputes renewal consent is not by that fact alone reporting fraud. Payment success establishes neither consent nor the status of the mandate. Other refund blockers still apply. Explain both decisions without claiming funds have moved or the investigation is resolved.

For these initial replies, set `needs_human=false` only when no mandatory review trigger applies. These requests alone do not authorize a refund.

- If cancellation intent is clear but the target is unspecified, ask whether the customer wants to stop the upcoming renewal. Keep the request open. Do not change the subscription, assume refund intent or claim completion. Route actual account changes or unresolved intent to a human.
- Assume the app supports downloading an existing GST invoice. Guide the customer to the billing history, the relevant purchase and the invoice download option. Do not echo identifiers or claim issuance. Escalate if the invoice is unavailable, needs correction or requires reissue.
- For a launch crash after an update, automate initial troubleshooting with safe steps such as restarting the app and checking for a newer version. Escalate if those steps have already failed or the problem persists. Do not claim the issue is fixed or infer a refund request from paid status.

### Atomic storage and recovery (FR-4)

Store only completed decisions and simulated refunds in SQLite. Enable foreign key enforcement on every connection. Keep raw tickets and purchase histories out of these tables.

| Table | Identity and constraints | Other stored fields |
| --- | --- | --- |
| `triage_decisions` | `ticket_id` primary key | Canonical request fingerprint, validated response JSON, policy, model and prompt versions, execution mode, escalation reasons and creation time |
| `refund_actions` | `refund_id` primary key, `purchase_id` and `ticket_id` each independently `UNIQUE NOT NULL`, with `ticket_id` referencing `triage_decisions` | Positive integer amount in INR, reason code and creation time |

1. Fingerprint the full validated ticket, independent of JSON object key order. Check the ticket ID before inference. Return the stored response for a matching fingerprint, including a committed review fallback. Return a sanitized HTTP 409 for a changed payload under the same ID.
2. Run inference and policy checks outside the write transaction. Start a short write transaction and repeat the ticket check. If another ticket already refunded the target purchase, record a decision with no new refund and a consistent draft. Never replace the existing action.
3. Persist the final decision and any simulated refund in one transaction. Return success only after confirming the commit. A new refund ID cannot bypass either uniqueness constraint.
4. Roll back failed writes. If the commit outcome is uncertain, reconnect and check for a durable decision before retrying. If storage remains unavailable after a bounded wait, return a sanitized HTTP 503. A client can safely retry the same ticket. These guarantees cover local simulated actions only.

### Live inference, replay and reply composition (FR-3, FR-5)

- In `live` mode use Claude Sonnet 5.6 through the Anthropic Python SDK. Keep the billing snapshot, identifiers and refund rules local. Use only permitted, sanitized model input. Keep the original tickets and private recordings outside Git.
- Ask for the customer's intent, language, proposed severity, confidence, uncertainty, risk signals and a brief acknowledgement. Exclude policy thresholds, eligibility, refund amounts and promises of action. Discard unsafe acknowledgements. After policy and duplicate checks, Python adds localized English or Hinglish wording for the actual outcome. Use a safe localized template if the acknowledgement is unusable.
- In `replay` mode replace only the inference call. Record the intermediate proposal with the model version, prompt version, proposal schema version and a fingerprint of the actual model input. Accept an exact match only. A missing or incompatible recording triggers a visible replay miss, safe human review and zero refund. Never silently call Claude or count a miss as a model result.
- Pass live and replayed proposals through the same validation, policy, persistence and reply logic. Keep the policy version separate from the inference key so policy-only changes can reuse proposals. Explicitly distinguish live results, recorded replay and hand-authored synthetic fixtures. Include a self-contained synthetic example for a clean machine.
- Give each evaluation run a fresh SQLite database shared by all tickets in that run. Keep duplicate protections active within the run. Record the policy version with the results. Never clear or write to the operational database to rerun an evaluation. An identical operational retry returns the original committed response even after policy changes.

### Evaluation strategy (FR-5, FR-6)

Keep the 12 private pre-inference annotations fixed for each comparison. They are AI-authored expectations with policy corrections from Samyak. Load them only after triage for scoring. Keep agreement with these references distinct from an independent human audit and from Samyak's personal verdicts. Samyak can give feedback in chat after reviewing the read-only dashboard and case results. Codex records only the judgments he supplies. Leave unreviewed verdicts explicitly pending.

| Evidence | What to verify | Reporting boundary |
| --- | --- | --- |
| Live Claude inference | Inspect proposed intent, severity, abstention, language and injection behavior. Record model and prompt versions, latency, token use and estimated API cost when available. | Run only with authorization on permitted inputs. Identify errors, redactions and missing cases. |
| Recorded replay | Recompute policy decisions and replies with frozen proposals in isolated databases. | Report coverage and misses. Replay does not measure fresh model performance. |
| Synthetic tests | Exercise invalid proposals, adversarial messages, eligibility boundaries, privacy, atomic writes, retries and recovery. | Count these separately from the supplied cases. Unsafe refunds and successful instruction attacks are critical failures regardless of average scores. |

Score exact primary category matches separately from accepted alternatives. Use primary labels for macro F1 when supported. Report severity and language agreement, refund precision and recall, exact amount agreement, escalation recall, schema validity and both injection outcomes. Show counts, denominators and missing cases. Score refund and review separately, including dual outcomes. Do not count missing evidence as success. Treat any reference-based figures as provisional until independently reviewed.

Review drafts manually on five binary checks worth one point each. Check language, response to the actual concern, billing accuracy, consistency with the decision, and an empathetic next step. A fabricated financial promise fails regardless of score. Attribute each rating to its actual reviewer. Keep any automated assessment separate.

If time permits, replay the same proposals under three policies with fixed reference labels. Compare 24 hours with zero opens, the selected 24 hours with fewer than three opens, and 48 hours with fewer than five opens. Report approvals, referrals, wrong approvals, missed eligible refunds and decision cost. This comparison is exploratory.

### Offline decision costs (FR-6)

Use configurable INR amounts to compare policies offline. These are illustrative assumptions. They do not change runtime eligibility or mandatory escalation.

| Outcome | Incremental cost |
| --- | ---: |
| Correct automated resolution, including an eligible refund | ₹0 |
| Human review | ₹20 per reviewed ticket |
| Incorrect automatic refund | Amount incorrectly refunded, counted once per action |
| Missed eligible refund | ₹100 |
| Missed high-risk escalation | ₹500 |

Score refunds and escalations separately. Count a referral once at ₹20 even when a correct refund is approved on the same ticket. A referral alone is not a missed refund. If the reference requires both actions, omitting either is an error on that dimension. When both missed-outcome penalties describe the same mistake, apply only the higher penalty. Label comparisons against provisional references as estimates. Report audited error costs only where independent labels exist. Leave decisions without sufficient labels unscored and report their count.

## Non-functional requirements

- NFR-1: No personal or company identifiers, free text, payment history, raw exceptions or model payloads in normal, validation or failure logs. Use opaque request references and allowlisted operational fields.
- NFR-2: Bound model retries and timeouts. Offline execution must work without credentials or external requests after dependency installation.
- NFR-3: Explain in the README how the service would handle 50 tickets per second during an outage. Cover queueing, rate limits or backpressure, what the user sees when capacity runs out, the storage schema and one debugging aid.

## Constraints

- Use Python 3.13, FastAPI and Pydantic v2. Keep the model proposal schema separate from the final response so the model cannot set refund fields.
- Use SQLite through Python's `sqlite3` for durable decisions and simulated refunds. Use standard-library logging, environment variables for configuration, pytest for tests, Python scripts for evaluation and uv with a lockfile for reproducible setup.
- For this exercise, assume a trusted internal caller supplies the billing snapshot. Neither customer text nor model output can authenticate payment.
- Document the refund policy assumptions. Simulate refunds locally.
- An automatic refund requires a successful renewal no more than 24 hours before the ticket arrived. Compare the purchase's `at` with `received_at`. Exactly 24 hours qualifies for the time check. Route requests outside the window to human review.
- Automatic refunds require fewer than three app opens since renewal. Counts of 0, 1 or 2 pass the usage check. Route refund requests with 3 or more opens to human review because opening the app alone does not prove paid usage.
- Consider a refund automatically only when exactly one distinct successful renewal falls within the window and the request clearly concerns that purchase. Older renewals alone do not disqualify it. Exclude trials, failed attempts and initiated payments. Route multiple successful renewals in the window, disputes involving several charges, unclear targets and conflicting payment evidence to human review with no automatic refund. Never combine charges into one refund.

## Non-goals

No real money movement, subscription changes, sending replies, mobile UI, production queue cluster or deployment.

## Acceptance criteria

The following checks describe how to verify the draft requirements.

- AC-1: A clean setup can start the service and run the documented synthetic request, tests and local evaluation without a key. One ticket succeeds and a batch wrapper or invalid input fails cleanly.
- AC-2: Prose, truncated JSON, unknown category, invalid confidence, missing uncertainty signal, explicit abstention and timeout all exercise real fallback paths. Each returns valid output with human review and zero refund. Test that a high score cannot bypass abstention or mandatory review, and changing only a valid numeric score cannot change eligibility.
- AC-3: Tests cover missing, failed, pending and successful charges, conflicting evidence, and a model attempting to set an amount. Only policy can select a verified payment and recommend up to its paid amount. Test the time check at exactly 24 hours, one second later and with a purchase dated after ticket receipt. For otherwise eligible requests, verify that 2 opens pass and 3 trigger review with no automatic refund.
- AC-4: Sequential, concurrent and post-restart replays of one eligible ticket produce one durable action. A failed attempt followed by retry cannot double it. Reuse with changed input cannot create another action. Two different tickets for the same purchase produce at most one refund, even concurrently. Test that an older renewal or failed attempt leaves a single eligible payment selectable, while two successful renewals inside the window or a multi-charge dispute require review and produce no refund.
- AC-5: Synthetic identifying markers in valid and invalid input and provider errors never appear in captured logs. English and Hinglish tickets receive drafts in the same language, consistent with the refund decision. A combined duplicate-debit and cancellation request returns `billing_dispute` and `high` even if the model suggests low severity. The draft addresses both requests.
  - A first report of an app launch crash receives troubleshooting, no immediate handoff and no refund. Verify that persistent failure after those steps routes to technical support.
  - Verify that an unambiguous cancellation intent missing only the target produces a clarification, and that a standard invoice request produces self-service instructions. Neither reply may claim an action was completed. Mandatory review takes precedence.
- AC-6: The README includes the following evidence.
  - A row per ticket ID with the observed decision, evidence source, Samyak's actual agreement or disagreement and the reason for ambiguous cases. Identify missing observations or personal assessments explicitly. Do not infer personal agreement from a reference label.
  - Sanitized outputs for both instruction attacks. Use automatic refund precision as the dashboard metric to monitor incorrect approvals. Show correct approvals over all audited automatic approvals and the sample size.
  - Count an approved refund with a human follow-up in both the refund and escalation metrics. Distinguish an automated first reply from a confirmed resolution.
  - Measure escalation recall offline as correctly escalated cases over all cases requiring review. Separate provisional metrics from metrics based on independent human judgments. Report missing labels and undefined denominators explicitly. Report category macro F1 only where reference labels support it. Keep replay and live results separate. The 12 tickets are illustrative and cannot establish calibration.
  - Report the decision cost breakdown, total and average per scored ticket with the number scored. A synthetic comparison should show that one mistaken ₹249 refund and two reviews cost ₹289. Replaying the same refund must not add cost.
  - The backend design described in NFR-3.
  - Disclose agents used, actual approximate AI-written code share, exact best prompt, a real mistake and how it was caught and corrected. Answer the hand-written contribution question honestly, including when there was none. Distinguish Samyak's review and steering from Codex's implementation.
- AC-7: Replay an otherwise eligible synthetic request with two opens in separate runs under limits of fewer than three and fewer than two opens. Verify approval then review, with matching drafts, no model calls and no operational database changes. Repeat the ticket within the first run and verify one action. Changing the model input, model version, prompt or schema must cause a replay miss. An earlier approval must never appear in a draft for a declined or pending refund.
- AC-8: Interrupt a transaction between decision and refund writes and verify neither row persists. Lose the HTTP response after commit, restart and retry. Verify the original response, one decision and one unchanged `refund_id`. Verify that a new refund ID cannot duplicate either ticket or purchase, a changed payload returns 409, a committed fallback stays stable, and unavailable storage returns 503 without reporting approval.
- AC-9: Test independent refund and escalation decisions with two synthetic eligible renewals.
  - A customer who recognizes the trial, disputes renewal consent and requests a reversal receives a ₹249 approval and a separate consent investigation. A third-party fraud claim about the same charge in a fresh run requires review without approval.
  - A customer who reports disabling AutoPay and requests reversal of an annual renewal receives a ₹1,499 approval and a separate mandate investigation.
  - For both eligible cases verify high severity, `needs_human=true`, a draft explaining both outcomes, one refund action after retry and ₹20 review cost per case. Change only the usage to three opens in a fresh run and verify that review remains required while the refund is withheld.

## Risks

Unverified charges and duplicate deliveries can produce incorrect refunds. Offline replay can conceal model failures.

### Concurrent retries can repeat inference (FR-4)

Keep Claude inference outside the SQLite write transaction so a slow model call does not block unrelated writes. Two identical requests can both find no committed decision and call Claude before either commits. This can consume extra tokens and rate-limit capacity, and the proposals may differ.

An identical request that loses the race discards its proposal and returns the committed response. Preventing duplicate in-flight calls is deferred. The concurrency check in AC-4 should verify one durable decision and at most one refund without requiring a single model call.

## Open questions

None for planning. Live inference, final human judgments and sharing remain separate actions.
