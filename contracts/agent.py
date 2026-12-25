"""API of the Agent service. `POST /ask` streams `step` events, then one `answer` event."""

from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

from contracts.retrieval import SearchResponse
from contracts.sql import Cell

Mode = Literal["question", "investigation"]
System = Literal["single", "pipeline", "agent"]
Source = Literal["user", "evaluation"]
Failure = Literal[
    "search_unavailable",
    "sql_unavailable",
    "model_unavailable",
    "model_error",
    "query_rejected",
    "step_limit",
    "repeated_call",
    "no_supported_claims",
    "internal_error",
]


class Settings(BaseModel):
    """Changed only by experiments. The web page always uses the defaults."""

    tables: int = Field(default=4, ge=0, le=20)
    definitions: int = Field(default=5, ge=0, le=10)
    temperature: float = Field(default=0, ge=0, le=2)
    write_text: bool = Field(default=True, description="False skips the sentence on the result")
    context: SearchResponse | None = Field(default=None, description="Replaces the first search")


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2_000)
    mode: Mode = "question"
    system: System = "agent"
    source: Source = Field(default="user", description="Keeps evaluation runs apart in the metrics")
    settings: Settings = Settings()

    @model_validator(mode="after")
    def supported(self) -> Self:
        if self.system == "single" and self.mode == "investigation":
            raise ValueError("The single-call system cannot run investigations")
        return self


class Step(BaseModel):
    number: int
    tool: str
    by: Literal["code", "model"]
    arguments: dict[str, Any] = {}
    result: str
    ok: bool = True
    elapsed_ms: float = 0


class QueryResult(BaseModel):
    id: str
    sql: str
    columns: list[str]
    rows: list[list[Cell]]
    truncated: bool = False


class Chart(BaseModel):
    type: Literal["number", "bar", "line", "scatter"]
    query: str
    title: str
    spec: dict[str, Any] | None = Field(default=None, description="Vega-Lite. None for a number")


class Claim(BaseModel):
    text: str = Field(description="One finding, with its numbers copied from the result")
    query: str = Field(description="The result that shows it, such as q2")


class Usage(BaseModel):
    model_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Answer(BaseModel):
    trace_id: str
    status: Literal["answered", "declined", "failed"]
    text: str
    failure: Failure | None = None
    short_answer: str = ""
    queries: list[QueryResult] = Field(default=[], description="The queries behind the answer")
    charts: list[Chart] = []
    claims: list[Claim] = []
    removed_claims: int = 0
    tables: list[str] = []
    definitions: list[str] = []
    invalid_calls: int = 0
    usage: Usage = Usage()
    elapsed_ms: float = 0


class StepEvent(BaseModel):
    type: Literal["step"] = "step"
    step: Step


class AnswerEvent(BaseModel):
    type: Literal["answer"] = "answer"
    answer: Answer


class Info(BaseModel):
    """What an evaluation run has to record, and what the page shows."""

    model: str
    dataset: str
    prompt_version: str
