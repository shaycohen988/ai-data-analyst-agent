"""Agent service: answers one request at a time, and streams every step."""

import asyncio
import json
import logging
import os
import uuid
from collections.abc import AsyncIterator, Generator, Iterator
from contextlib import aclosing
from pathlib import Path

import httpx2
import openai
from fastapi import FastAPI, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from starlette.types import Receive, Scope, Send

from contracts.agent import Answer, AnswerEvent, AskRequest, Info, StepEvent
from services.agent import prompts
from services.agent.clients import (
    CONTEXT_TOKENS,
    Clients,
    ModelClient,
    ModelError,
    ModelUnavailable,
    RetrievalClient,
    SearchUnavailable,
    SqlClient,
    SqlUnavailable,
)
from services.agent.metrics import Metrics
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
    request: AskRequest, clients: Clients, traces: Path, metrics: Metrics
) -> Iterator[StepEvent | AnswerEvent]:
    trace = Trace(traces, trace_id=uuid.uuid4().hex[:12])
    trace.write(
        "request",
        request=request.model_dump(),
        model=clients.model.name,
        prompt_version=prompts.VERSION,
    )
    run = Run(request, clients, trace)
    try:
        final = yield from solve(run)
        trace.write("answer", **final.model_dump())
        yield AnswerEvent(answer=final)
    except GeneratorExit:
        # Also if the run failed after the user had left, because nobody received that answer.
        trace.write("cancelled")
        metrics.record(request, "cancelled", elapsed_ms=run.elapsed_ms, usage=run.usage)
        raise
    metrics.record(
        request,
        final.status,
        elapsed_ms=final.elapsed_ms,
        usage=final.usage,
        failure=final.failure,
    )


def solve(run: Run) -> Generator[StepEvent, None, Answer]:
    """Yields each step. Whatever goes wrong becomes an answer that says so."""
    solution = SYSTEMS[run.request.system](run)
    try:
        while True:
            try:
                yield StepEvent(step=next(solution))
            except StopIteration as finished:
                return finished.value
    except tuple(FAILURES) as error:
        run.trace.write("error", error=repr(error))
        return run.failed(FAILURES[type(error)])
    except Exception as error:
        # The user gets a plain failure. The details are in the trace and in the log.
        log.exception("trace=%s", run.trace.trace_id)
        run.trace.write("error", error=repr(error))
        return run.failed("internal_error")


class ClosingResponse(StreamingResponse):
    """Ends the run as soon as the user leaves. Without this, an abandoned run keeps the lock."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async with aclosing(self.body_iterator):
            await super().__call__(scope, receive, send)


def create_app(clients: Clients, traces: Path, dataset: str) -> FastAPI:
    app = FastAPI(title="Agent service")
    traces.mkdir(parents=True, exist_ok=True)
    metrics = Metrics()
    one_at_a_time = asyncio.Lock()  # The laptop runs a single model.

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(PAGE)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/info")
    def info() -> Info:
        return Info(model=clients.model.name, dataset=dataset, prompt_version=prompts.VERSION)

    @app.get("/metrics")
    def metrics_page() -> Response:
        return metrics.page()

    @app.post("/ask")
    async def ask(request: AskRequest) -> StreamingResponse:
        async def stream() -> AsyncIterator[str]:
            async with one_at_a_time:
                events = answer(request, clients, traces, metrics)
                try:
                    while event := await run_in_threadpool(next, events, None):
                        yield f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"
                finally:
                    events.close()

        return ClosingResponse(stream(), media_type="text/event-stream")

    return app


def app() -> FastAPI:
    env = os.environ

    def http(address: str, seconds: float) -> httpx2.Client:
        return httpx2.Client(base_url=address, timeout=httpx2.Timeout(seconds, connect=2))

    clients = Clients(
        retrieval=RetrievalClient(http(env.get("RETRIEVAL_URL", "http://retrieval:8000"), 10)),
        # Longer than the 10-second limit of the SQL service, which answers in any case.
        sql=SqlClient(http(env.get("SQL_URL", "http://sql:8000"), 15)),
        model=ModelClient(
            openai.OpenAI(
                base_url=env["MODEL_URL"],
                api_key=env.get("MODEL_API_KEY") or "none",
                timeout=httpx2.Timeout(float(env.get("MODEL_TIMEOUT_SECONDS") or 300), connect=5),
                max_retries=1,
            ),
            name=env["MODEL_NAME"],
            extra_body=json.loads(env.get("MODEL_EXTRA_BODY") or "{}"),
            context_tokens=int(env.get("MODEL_CONTEXT_TOKENS") or CONTEXT_TOKENS),
        ),
    )
    service = create_app(
        clients,
        traces=Path(env.get("TRACES_PATH", "/data/traces")),
        dataset=env.get("DATASET", "sample"),
    )
    # Stops a web page from reaching this service through a manipulated domain name.
    hosts = env.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    service.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    return service
