"""The state of one request: what was found, what was run, and what it cost."""

import time
from collections.abc import Generator
from typing import Any

from contracts.agent import (
    Answer,
    AskRequest,
    Chart,
    Failure,
    QueryResult,
    Step,
    Usage,
)
from contracts.retrieval import (
    Definition,
    SearchRequest,
    SearchResponse,
    Table,
    ValuesRequest,
    ValuesResponse,
)
from contracts.sql import RunRequest, RunResponse
from services.agent.clients import Clients, Reply
from services.agent.trace import Trace

# A system yields each step as it happens, and returns the answer.
Solution = Generator[Step, None, Answer]

FAILURE_TEXT: dict[Failure, str] = {
    "search_unavailable": "Search is unavailable, so the right tables could not be found.",
    "sql_unavailable": "The database is unavailable, so no answer could be checked.",
    "model_unavailable": "The model is unavailable.",
    "model_error": "The model could not process this request. It may be too long.",
    "query_rejected": "No reliable query was found.",
    "step_limit": "No reliable answer was found within the step limit.",
    "repeated_call": "The agent repeated the same step and was stopped.",
    "no_supported_claims": "The results did not support any of the conclusions.",
    "internal_error": "Something went wrong inside the agent service.",
}


class Run:
    def __init__(self, request: AskRequest, clients: Clients, trace: Trace):
        self.request = request
        self.clients = clients
        self.trace = trace
        self.started = time.perf_counter()
        self.steps: list[Step] = []
        self.tables: dict[str, Table] = {}
        self.hidden: set[str] = set()  # Tables that were found, but whose schema was shortened.
        self.definitions: dict[int, Definition] = {}
        self.queries: dict[str, QueryResult] = {}
        self.charts: list[Chart] = []
        self.warned: set[str] = set()  # Soft checks object once, then accept.
        self.invalid_calls = 0
        self.usage = Usage()

    @property
    def elapsed_ms(self) -> float:
        return _since(self.started)

    def search(self, query: str, tables: int, definitions: int) -> SearchResponse:
        request = SearchRequest(query=query, tables=tables, definitions=definitions)
        return self.clients.retrieval.search(request, self.trace.trace_id)

    def remember(self, found: SearchResponse) -> SearchResponse:
        """Keeps what was found for the answer, and returns only what the model does not see yet."""
        visible = self.tables.keys() - self.hidden
        new = SearchResponse(
            tables=[t for t in found.tables if t.name not in visible],
            definitions=[d for d in found.definitions if d.id not in self.definitions],
        )
        self.tables |= {table.name: table for table in new.tables}
        self.hidden -= {table.name for table in new.tables}
        self.definitions |= {definition.id: definition for definition in new.definitions}
        return new

    def values(self, text: str, table: str = "", column: str = "") -> ValuesResponse:
        request = ValuesRequest(text=text, table=table or None, column=column or None)
        return self.clients.retrieval.values(request, self.trace.trace_id)

    def sql(self, sql: str) -> RunResponse:
        return self.clients.sql.run(RunRequest(sql=sql), self.trace.trace_id)

    def keep(self, sql: str, response: RunResponse) -> QueryResult:
        """Gives a result an id, so that charts and claims can refer to it."""
        result = QueryResult(
            id=f"q{len(self.queries) + 1}",
            sql=sql,
            columns=response.columns,
            rows=response.rows,
            truncated=response.truncated,
        )
        self.queries[result.id] = result
        return result

    def ask_model(self, messages: list[dict], tools: list[dict] | None = None) -> Reply:
        started = time.perf_counter()
        reply = self.clients.model.reply(messages, self.request.settings.temperature, tools)
        self.usage.model_calls += 1
        self.usage.prompt_tokens += reply.usage.prompt_tokens
        self.usage.completion_tokens += reply.usage.completion_tokens
        self.trace.write(
            "model",
            last_message=messages[-1],
            reply=reply.text,
            call=vars(reply.call) if reply.call else None,
            usage=reply.usage.model_dump(),
            elapsed_ms=_since(started),
        )
        return reply

    def step(
        self,
        tool: str,
        result: str,
        *,
        by: str,
        started: float,
        arguments: dict[str, Any] | None = None,
        ok: bool = True,
    ) -> Step:
        step = Step(
            number=len(self.steps) + 1,
            tool=tool,
            by=by,
            arguments=arguments or {},
            result=result,
            ok=ok,
            elapsed_ms=_since(started),
        )
        self.steps.append(step)
        self.trace.write("step", **step.model_dump())
        return step

    def answered(self, text: str, **details: Any) -> Answer:
        return self._finish(status="answered", text=text, **details)

    def declined(self, reason: str) -> Answer:
        return self._finish(status="declined", text=reason)

    def failed(self, failure: Failure) -> Answer:
        return self._finish(status="failed", text=FAILURE_TEXT[failure], failure=failure)

    def _finish(self, **details: Any) -> Answer:
        return Answer(
            trace_id=self.trace.trace_id,
            tables=list(self.tables),
            definitions=[definition.text for definition in self.definitions.values()],
            invalid_calls=self.invalid_calls,
            usage=self.usage,
            elapsed_ms=self.elapsed_ms,
            **details,
        )


def _since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)
