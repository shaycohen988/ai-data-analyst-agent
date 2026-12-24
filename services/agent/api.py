"""Agent service: answers one request at a time, and streams every step."""

import json
import logging
import os
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx2
import openai
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse

from contracts.agent import AnswerEvent, AskRequest, Info, StepEvent
from services.agent import prompts
from services.agent.clients import (
    Clients,
    ModelClient,
    ModelError,
    ModelUnavailable,
    RetrievalClient,
    SearchUnavailable,
    SqlClient,
    SqlUnavailable,
)
from services.agent.run import Run
from services.agent.systems import SYSTEMS
from services.agent.trace import Trace

log = logging.getLogger("uvicorn.error")
PAGE = Path(__file__).parent / "static" / "index.html"

FAILURES = {
    SearchUnavailable: "search_unavailable",
    SqlUnavailable: "sql_unavailable",
    ModelUnavailable: "model_unavailable",
    ModelError: "model_error",
}


def answer(
    request: AskRequest, clients: Clients, traces: Path
) -> Iterator[StepEvent | AnswerEvent]:
    trace = Trace(traces, trace_id=uuid.uuid4().hex[:12])
    trace.write(
        "request",
        request=request.model_dump(),
        model=clients.model.name,
        prompt_version=prompts.VERSION,
    )
    run = Run(request, clients, trace)
    solution = SYSTEMS[request.system](run)
    try:
        while True:
            try:
                yield StepEvent(step=next(solution))
            except StopIteration as finished:
                final = finished.value
                break
    except tuple(FAILURES) as error:
        trace.write("error", error=repr(error))
        final = run.failed(FAILURES[type(error)])
    except Exception as error:
        # The user gets a plain failure. The details are in the trace and in the log.
        log.exception("trace=%s", trace.trace_id)
        trace.write("error", error=repr(error))
        final = run.failed("internal_error")
    trace.write("answer", **final.model_dump())
    yield AnswerEvent(answer=final)


def create_app(clients: Clients, traces: Path, dataset: str) -> FastAPI:
    app = FastAPI(title="Agent service")
    traces.mkdir(parents=True, exist_ok=True)
    one_at_a_time = threading.Lock()  # The laptop runs a single model.

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(PAGE)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/info")
    def info() -> Info:
        return Info(model=clients.model.name, dataset=dataset, prompt_version=prompts.VERSION)

    @app.post("/ask")
    def ask(request: AskRequest) -> StreamingResponse:
        def stream() -> Iterator[str]:
            with one_at_a_time:
                for event in answer(request, clients, traces):
                    yield f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


def app() -> FastAPI:
    env = os.environ
    return create_app(
        Clients(
            retrieval=RetrievalClient(
                httpx2.Client(
                    base_url=env.get("RETRIEVAL_URL", "http://retrieval:8000"), timeout=10
                )
            ),
            # Longer than the 10-second limit of the SQL service, which answers in any case.
            sql=SqlClient(
                httpx2.Client(base_url=env.get("SQL_URL", "http://sql:8000"), timeout=15)
            ),
            model=ModelClient(
                openai.OpenAI(
                    base_url=env["MODEL_URL"],
                    api_key=env.get("MODEL_API_KEY") or "none",
                    timeout=float(env.get("MODEL_TIMEOUT_SECONDS") or 300),
                    max_retries=1,
                ),
                name=env["MODEL_NAME"],
                extra_body=json.loads(env.get("MODEL_EXTRA_BODY") or "{}"),
            ),
        ),
        traces=Path(env.get("TRACES_PATH", "/data/traces")),
        dataset=env.get("DATASET", "sample"),
    )
