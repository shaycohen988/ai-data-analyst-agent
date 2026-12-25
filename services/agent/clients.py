"""Calls to the Retrieval service, the SQL service and the model."""

from dataclasses import dataclass, field
from typing import Any

import httpx2
import openai
from pydantic import BaseModel

from contracts import TRACE_HEADER
from contracts.agent import Usage
from contracts.retrieval import SearchRequest, SearchResponse, ValuesRequest, ValuesResponse
from contracts.sql import RunRequest, RunResponse

CONTEXT_TOKENS = 24_576  # Unless a setting says otherwise.
MAX_REPLY_TOKENS = 2_048


class Unavailable(Exception):
    """A service did not answer, even after one retry."""


class SearchUnavailable(Unavailable):
    pass


class SqlUnavailable(Unavailable):
    pass


class ModelUnavailable(Unavailable):
    pass


class ModelError(Exception):
    """The model server answered, but refused the request. Usually the text is too long."""


class RetrievalClient:
    def __init__(self, http: httpx2.Client):
        self.http = http

    def search(self, request: SearchRequest, trace_id: str) -> SearchResponse:
        data = _post(self.http, "/search", request, trace_id, SearchUnavailable)
        return SearchResponse.model_validate(data)

    def values(self, request: ValuesRequest, trace_id: str) -> ValuesResponse:
        data = _post(self.http, "/values", request, trace_id, SearchUnavailable)
        return ValuesResponse.model_validate(data)


class SqlClient:
    def __init__(self, http: httpx2.Client):
        self.http = http

    def run(self, request: RunRequest, trace_id: str) -> RunResponse:
        return RunResponse.model_validate(
            _post(self.http, "/run", request, trace_id, SqlUnavailable)
        )


def _post(
    http: httpx2.Client, path: str, request: BaseModel, trace_id: str, error: type[Unavailable]
) -> Any:
    # Every call only reads, so repeating it is safe.
    for last_attempt in (False, True):
        try:
            response = http.post(path, json=request.model_dump(), headers={TRACE_HEADER: trace_id})
            if response.status_code < 500:
                response.raise_for_status()
                return response.json()
            reason = f"status {response.status_code}"
        except httpx2.TransportError as exception:
            reason = repr(exception)
        if last_attempt:
            raise error(reason)


@dataclass
class ToolCall:
    name: str
    arguments: str


@dataclass
class Reply:
    text: str = ""
    call: ToolCall | None = None
    usage: Usage = field(default_factory=Usage)


class ModelClient:
    """Any server with an OpenAI-compatible chat API."""

    def __init__(
        self,
        client: openai.OpenAI,
        name: str,
        extra_body: dict | None = None,
        context_tokens: int = CONTEXT_TOKENS,
    ):
        self.client = client
        self.name = name
        self.extra_body = extra_body or {}
        self.context_tokens = context_tokens

    @property
    def prompt_limit(self) -> int:
        """What is left of the window for the prompt."""
        return self.context_tokens - MAX_REPLY_TOKENS

    def reply(
        self, messages: list[dict], temperature: float, tools: list[dict] | None = None
    ) -> Reply:
        options: dict[str, Any] = {"tools": tools, "tool_choice": "required"} if tools else {}
        try:
            completion = self.client.chat.completions.create(
                model=self.name,
                messages=messages,
                temperature=temperature,
                max_tokens=MAX_REPLY_TOKENS,
                extra_body=self.extra_body,
                **options,
            )
        except (openai.APIConnectionError, openai.InternalServerError) as exception:
            raise ModelUnavailable(str(exception)) from exception
        except openai.APIStatusError as exception:
            raise ModelError(str(exception)) from exception

        message = completion.choices[0].message
        # One action per step. A second call in the same reply was chosen without seeing the
        # result of the first, so it is dropped.
        call = message.tool_calls[0].function if message.tool_calls else None
        used = completion.usage
        return Reply(
            text=message.content or "",
            call=ToolCall(call.name, call.arguments or "{}") if call else None,
            usage=Usage(
                model_calls=1,
                prompt_tokens=used.prompt_tokens if used else 0,
                completion_tokens=used.completion_tokens if used else 0,
            ),
        )


@dataclass
class Clients:
    retrieval: RetrievalClient
    sql: SqlClient
    model: ModelClient
