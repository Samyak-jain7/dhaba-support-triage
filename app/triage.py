"""Coordinate inference and policy without holding a database lock across inference."""

from collections.abc import Callable
from dataclasses import replace

from pydantic import ValidationError

from .model import ModelUnavailable
from .policy import Decision, decide
from .replay import ReplayMiss
from .schemas import ModelProposal, Ticket, TriageResponse
from .storage import RunInfo, Store


def triage(
    ticket: Ticket,
    store: Store,
    *,
    infer: Callable[[], ModelProposal],
    run: RunInfo,
    policy: Callable[[Ticket, ModelProposal | None], Decision] = decide,
) -> TriageResponse:
    """The caller binds inference to permitted input and supplies server-owned policy."""
    prior = store.lookup(ticket)
    if prior is not None:
        return prior

    failure = None
    try:
        proposal = ModelProposal.model_validate(infer())
    except ReplayMiss:
        failure = "replay_miss"
    except ModelUnavailable as error:
        failure = str(error)
    except TimeoutError:
        failure = "model_timeout"
    except ValidationError:
        failure = "invalid_proposal"

    if failure is not None:
        decision = policy(ticket, None)
        reasons = (set(decision.review_reasons) - {"model_failure"}) | {failure}
        decision = replace(decision, review_reasons=tuple(sorted(reasons)))
        return store.save(ticket, decision, run)

    decision = policy(ticket, proposal)
    return store.save(ticket, decision, run, acknowledgement=proposal.acknowledgement)
