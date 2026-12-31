"""Render the final decision without copying untrusted financial claims."""

from .policy import Decision
from .schemas import TriageResponse


def compose_response(decision: Decision, *, acknowledgement: str = "") -> TriageResponse:
    """Call after duplicate checks so the draft describes the committed outcome."""
    hinglish = decision.language == "hinglish"
    reasons = decision.review_reasons
    topics = decision.topics
    refund = decision.refund

    def localized(english: str, hindi_english: str) -> str:
        return hindi_english if hinglish else english

    # Accept only known, language-matched openings. A blocklist could miss a promise or PII.
    openings = (
        ("Aapki baat samajh aayi.", "Batane ke liye shukriya.")
        if hinglish else ("Thanks for reaching out.", "I'm sorry for the trouble.")
    )
    opening = acknowledgement if acknowledgement in openings else openings[0]
    financial = ""

    if refund.approved:
        financial = localized(
            f"Your ₹{refund.amount_inr:,} refund is approved.",
            f"Aapka ₹{refund.amount_inr:,} ka refund approve ho gaya hai.",
        )
    elif refund.reason == "already_refunded":
        financial = localized(
            "A refund was already approved for this payment. No second refund was issued.",
            "Is payment ka refund pehle hi approve hua tha. Doosra refund issue nahi hua.",
        )
    elif refund.reason != "no_refund_requested":
        financial = localized(
            "Your refund request needs review before we can approve it.",
            "Refund approve karne se pehle aapki request check karni hogi.",
        )

    follow_up = []

    def say(english: str, hindi_english: str) -> None:
        follow_up.append(localized(english, hindi_english))

    if "consent_dispute" in reasons:
        say("Our team will check how consent for the renewal was recorded.",
            "Hamari team check karegi ki renewal ke liye aapki permission kaise record hui.")
    if "autopay_dispute" in reasons:
        say("Our team will check the AutoPay history for this renewal.",
            "Hamari team is renewal ki AutoPay history check karegi.")
    if "duplicate_debit" in reasons:
        say("Our team will check whether you were charged twice.",
            "Hamari team check karegi ki payment do baar kati hai ya nahi.")
    if {"fraud", "account_compromise", "third_party"}.intersection(reasons):
        say("Our team needs to verify the account securely before taking action.",
            "Koi action lene se pehle hamari team ko account securely verify karna hoga.")
    if "cancel" in topics:
        if "account_change" in reasons:
            say("Our team will review your cancellation request.",
                "Hamari team aapki cancellation request check karegi.")
        else:
            say("Do you want to stop the next automatic renewal?",
                "Kya aap agla automatic renewal rokna chahte hain?")

    if "payment_pending" in reasons:
        say("Payment confirmation is pending. Please avoid paying again while we check your access.",
            "Payment abhi confirm nahi hui hai. Hum access check karenge. Abhi dobara payment na karein.")
    elif "access_verification" in reasons:
        say("Our team will check your account access. Please keep your sign-in details private.",
            "Hamari team aapka account access check karegi. Apni login details share na karein.")
    elif "invoice_support" in reasons:
        say("Our billing team will review the invoice issue.",
            "Hamari billing team invoice ka issue check karegi.")
    elif "persistent_crash" in reasons:
        say("Our technical team will investigate the repeated crashes.",
            "Hamari technical team baar-baar app crash hone ki wajah check karegi.")
    elif not decision.needs_human and "invoice" in topics:
        say("Open Billing History, select the payment and choose Download GST Invoice.",
            "Billing History kholiye, payment select kijiye aur Download GST Invoice chuniye.")
    elif not decision.needs_human and "crash" in topics:
        say("Try restarting the app and checking for an update. If it still crashes, reply for technical help.",
            "App restart kijiye aur update check kijiye. Agar phir bhi crash ho, technical help ke liye reply kijiye.")

    if decision.needs_human and not follow_up:
        say("A support agent will review your request and follow up.",
            "Hamari support team aapki request check karke aapse sampark karegi.")
    elif not financial and not follow_up:
        say("We've received your feedback. Thanks for helping us improve the app.",
            "Aapka feedback mil gaya hai. App behtar banane mein madad ke liye shukriya.")

    return TriageResponse(
        category=decision.category,
        severity=decision.severity,
        refund=refund,
        reply_draft=" ".join(part for part in (opening, financial, *follow_up) if part),
        needs_human=decision.needs_human,
        confidence=decision.confidence,
    )
