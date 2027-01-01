"""Run with uv run --locked uvicorn app.main:app. Replay is the default."""

import json
import os
from functools import cache
from pathlib import Path
from time import monotonic
from uuid import uuid4

from fastapi import Body, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import model
from .logging_config import configure_logging, log_request
from .replay import ReplayMiss, replay
from .schemas import ModelInput, ModelProposal, Ticket, TriageResponse
from .storage import RunInfo, StorageUnavailable, Store, TicketConflict
from .triage import triage

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def create_app(
    *,
    mode: str = "replay",
    database: Path = Path("triage.sqlite3"),
    recordings: Path | None = None,
    reviewed_inputs: Path = FIXTURES / "reviewed_inputs.json",
) -> FastAPI:
    if mode not in {"live", "replay"}:
        raise ValueError("MODEL_MODE must be replay or live")
    configure_logging()
    synthetic = mode == "replay" and recordings is None
    version = "synthetic-v1" if synthetic else model.MODEL
    run = RunInfo("synthetic" if synthetic else mode, version, model.PROMPT_VERSION, "policy-v1")
    api = FastAPI(title="Dhaba support triage")

    @cache
    def ledger() -> Store:
        return Store(database)

    @api.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "Expected a single valid ticket"}, status_code=422)

    @api.middleware("http")
    async def request_context(request: Request, call_next):
        ref = uuid4().hex
        start = monotonic()
        request.state.inference = "none"
        try:
            response = await call_next(request)
        except Exception:
            # Do not pass arbitrary exception text to the server's traceback logger.
            response = JSONResponse({"detail": "Unable to process request"}, status_code=500)
        response.headers["X-Request-ID"] = ref
        response.headers["X-Triage-Mode"] = mode
        response.headers["X-Inference"] = request.state.inference
        log_request(ref, response.status_code, mode, request.state.inference, start)
        return response

    examples = None
    if synthetic:
        examples = {
            "demo": {
                "summary": "Synthetic renewal refund",
                "value": json.loads((FIXTURES / "ticket.json").read_bytes()),
            }
        }

    @api.post("/triage", response_model=TriageResponse)
    def post_triage(
        request: Request, ticket: Ticket = Body(openapi_examples=examples)
    ) -> TriageResponse | JSONResponse:
        def infer() -> ModelProposal:
            try:
                if synthetic:
                    message = ModelInput(subject=ticket.subject, body=ticket.body)
                else:
                    message = model.reviewed_input(ticket, reviewed_inputs)
                if mode == "live":
                    request.state.inference = "live"
                    return model.claude(message)
                record = replay(
                    recordings or FIXTURES / "proposals.json",
                    model.replay_key(message, version),
                    expected_source="synthetic" if synthetic else "recorded",
                )
                request.state.inference = record.source
                return record.proposal
            except ReplayMiss:
                request.state.inference = "replay_miss"
                raise
            except model.ModelUnavailable:
                if mode == "replay":
                    request.state.inference = "replay_miss"
                    raise ReplayMiss("No matching reviewed input") from None
                request.state.inference = "unavailable"
                raise
            except TimeoutError:
                request.state.inference = "timeout"
                raise

        try:
            result = triage(ticket, ledger(), infer=infer, run=run)
        except TicketConflict:
            return JSONResponse({"detail": "Ticket ID conflicts with prior input"}, status_code=409)
        except StorageUnavailable:
            return JSONResponse({"detail": "Decision storage unavailable"}, status_code=503)
        if request.state.inference == "none":
            request.state.inference = "stored"
        return result

    return api


app = create_app(
    mode=os.getenv("MODEL_MODE", "replay"),
    database=Path(os.getenv("TRIAGE_DB", "triage.sqlite3")),
    recordings=Path(os.environ["REPLAY_PATH"]) if os.getenv("REPLAY_PATH") else None,
    reviewed_inputs=Path(os.getenv("REVIEWED_INPUTS_PATH", FIXTURES / "reviewed_inputs.json")),
)
