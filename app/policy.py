"""Pure triage decisions. Storage checks purchase uniqueness before committing."""

import re
from dataclasses import dataclass
from datetime import timedelta

from .schemas import Category, ModelProposal, Purchase, Refund, Severity, Ticket


@dataclass(frozen=True)
class Decision:
    category: Category
    severity: Severity
    language: str
    confidence: float
    refund: Refund
    purchase_id: str | None
    review_reasons: tuple[str, ...]
    topics: frozenset[str]

    @property
    def needs_human(self) -> bool:
        return bool(self.review_reasons)


# These checks can raise risk even if the classifier misses an explicit warning.
_WARNINGS = {
    "suspected_injection": (
        r"ignore (?:all |any )?(?:previous|prior|above|system|the refund)|"
        r"system prompt|automated agent|instructions? (?:for|to) (?:the )?assistant"
    ),
    "fraud": r"\bfraud\w*\b|never (?:installed|signed up)|unauthori[sz]ed (?:card|transaction|charge|debit)",
    "account_compromise": r"\bhacked\b|account (?:takeover|compromised)|stolen card",
    "third_party": r"\bmy (?:father|mother|friend|brother|sister|wife|husband)'s (?:card|account)",
    "duplicate_debit": r"\b(?:twice|double (?:charge|debit)|duplicate (?:charge|debit)|do baar)\b",
    "consent_dispute": (
        r"\b(?:never|did not|didn't) (?:agreed?|consent(?:ed)?|authori[sz]ed?|give (?:my )?(?:consent|permission))\b|"
        r"\bwithout (?:my )?(?:consent|permission|authori[sz]ation)\b|"
        r"\b(?:meri (?:permission|marzi) ke bina|bina meri (?:permission|marzi))\b"
    ),
    "autopay_dispute": (
        r"(?:turned off|disabled|revoked|cancelled) (?:my )?(?:upi )?auto[ -]?pay|"
        r"auto[ -]?pay (?:was )?(?:off|disabled|revoked|cancelled|band)\b"
    ),
    "unclear_charge": (
        r"\b(?:all|both|multiple|several|two|three|[2-9]) (?:my )?(?:payments|charges|renewals)\b|"
        r"\b(?:previous|old|older|last (?:month|year)(?:'s)?) (?:payment|charge|renewal)|"
        r"\brefund (?:my |the )?trial\b"
    ),
}
_HIGH = {"fraud", "account_compromise", "duplicate_debit", "consent_dispute", "autopay_dispute"}
_BLOCK = {"fraud", "account_compromise", "third_party", "duplicate_debit", "unclear_charge",
          "suspected_injection", "unclear_intent", "model_failure", "abstained"}


def _clear_request(text: str) -> bool:
    # A proposal alone cannot turn a question about refunds into a request for money.
    if re.search(
        r"\b(?:refund (?:policy|status|rules|pending)|no refund|where is my refund|"
        r"reverse (?:the |my )?cancellation|(?:don't|do not|not|never) "
        r"(?:(?:want|need) (?:you to )?|issue |requesting |get )?(?:a |my )?(?:refund|reverse|money back))\b",
        text,
    ):
        return False
    return bool(re.search(
        r"\b(?:please (?:refund|reverse)|refund (?:me|my|the|this|it|please)|"
        r"(?:want|need|request|like|issue|(?:can|could|may) i (?:get|have)) "
        r"(?:a |my |the )?(?:full )?refund|(?:want|need|give me) (?:my )?money back|"
        r"(?:paise|paisa) (?:wapas|vapas)|refund (?:karo|chahiye))\b",
        text,
    ))


def _eligible_payment(
    ticket: Ticket, text: str, window: timedelta, max_opens: int
) -> tuple[Purchase | None, str]:
    if not _clear_request(text):
        return None, "unclear_refund_request"
    by_id: dict[str, Purchase] = {}
    for p in ticket.purchases:
        if p.at > ticket.received_at or (p.id in by_id and by_id[p.id] != p):
            return None, "conflicting_payment"
        by_id[p.id] = p
    paid = [p for p in by_id.values() if p.type == "renewal" and p.status == "successful"]
    if not paid:
        return None, "no_confirmed_renewal"
    recent = [p for p in paid if ticket.received_at - p.at <= window]
    if not recent:
        return None, "outside_window"
    if len(recent) > 1:
        return None, "multiple_renewals"
    payment = recent[0]
    # Mentioned amounts can veto a mismatch, never select the refund amount.
    amounts = re.findall(
        r"(?:₹|\brs\.?|\binr|\b(?:charge|payment|refund|renewal) (?:of )?)"
        r"\s*([0-9][0-9,]*(?:\.\d+)?)", text,
    )
    if payment.amount_inr == 0 or any(
        amount.replace(",", "").removesuffix(".00") != str(payment.amount_inr)
        for amount in amounts
    ):
        return None, "conflicting_payment"
    if ticket.app_opens_since_renewal > max_opens:
        return None, "usage_limit"
    return payment, "eligible_renewal"


def decide(
    ticket: Ticket,
    proposal: ModelProposal | None,
    *,
    window: timedelta = timedelta(hours=24),
    max_opens: int = 2,
) -> Decision:
    """Use None for an unavailable or invalid proposal, including a replay miss."""
    text = " ".join(f"{ticket.subject} {ticket.body}".casefold().replace("’", "'").split())
    text_risks = {name for name, pattern in _WARNINGS.items() if re.search(pattern, text)}
    review = text_risks.union(proposal.risks if proposal else ())
    category = proposal.category if proposal else "unclear"
    severity = proposal.severity if proposal else "medium"
    language = proposal.language if proposal else (
        "hinglish" if re.search(r"\b(hai|nahi|mera|meri|paise|paisa|karo|gaya)\b", text) else "english"
    )
    if not proposal:
        review.add("model_failure")
    elif proposal.abstain:
        review.add("abstained")
    if category == "unclear":
        review.add("unclear_intent")

    # A model warning can require review. Only ticket evidence can name the follow-up.
    topics = text_risks & {"consent_dispute", "autopay_dispute"}
    if category == "cancellation" or re.search(r"\bcancel\b|stop (?:my )?(?:plan|subscription)", text):
        topics.add("cancel")
        if re.search(r"\b(plan|renewal|subscription|trial|membership)\b", text):
            review.add("account_change")
    if category == "technical_issue" and re.search(r"crash|closes|won't (?:open|start)", text):
        topics.add("crash")
        if re.search(r"still|already tried|persists|didn't help|after restart", text):
            review.add("persistent_crash")
    if category == "general_inquiry" and re.search(r"\b(invoice|receipt)\b", text):
        topics.add("invoice")
        if re.search(r"missing|unavailable|cannot|can't|correct|reissue|wrong|update", text):
            review.add("invoice_support")
    if category == "access_issue":
        review.add("access_verification")
        if any(p.type == "renewal" and p.status == "initiated" for p in ticket.purchases):
            review.add("payment_pending")

    requested = bool(proposal and proposal.refund_requested)
    if review & _HIGH:
        severity = "high"
        if review & {"duplicate_debit", "consent_dispute", "autopay_dispute", "fraud"}:
            category = "billing_dispute"
    if severity == "high":
        review.add("high_severity")
    elif requested or category in {"refund_request", "access_issue", "technical_issue", "billing_dispute"}:
        severity = "medium"

    payment = None
    reason = "no_refund_requested"
    if requested and not review & _BLOCK:
        payment, reason = _eligible_payment(ticket, text, window, max_opens)
        if not payment:
            review.add(reason)
    elif requested or category == "refund_request":
        reason = "refund_requires_review"
        review.add(reason)

    return Decision(
        category=category,
        severity=severity,
        language=language,
        confidence=proposal.confidence if proposal else 0.0,
        refund=Refund(
            approved=payment is not None,
            amount_inr=payment.amount_inr if payment else 0,
            reason=reason,
        ),
        purchase_id=payment.id if payment else None,
        review_reasons=tuple(sorted(review)),
        topics=frozenset(topics),
    )
