"""Allowlist the HTTP event fields. Request content and provider diagnostics stay out."""

import logging
from time import monotonic

log = logging.getLogger("dhaba.triage")


def configure_logging() -> None:
    # Access logs include client IPs and queries. SDK debug logs may include full prompts.
    for name in ("uvicorn.access", "anthropic", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)
    log.setLevel(logging.INFO)
    if not log.hasHandlers():
        log.addHandler(logging.StreamHandler())


def log_request(ref: str, status: int, mode: str, inference: str, start: float) -> None:
    log.info(
        "request_id=%s status=%d mode=%s inference=%s duration_ms=%d",
        ref, status, mode, inference, round((monotonic() - start) * 1000),
    )
