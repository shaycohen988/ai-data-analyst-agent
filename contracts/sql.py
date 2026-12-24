"""API of the SQL service."""

from typing import Literal

from pydantic import Field

from contracts import Message

Cell = str | int | float | None


class RunRequest(Message):
    sql: str = Field(min_length=1, max_length=20_000)
    max_rows: int = Field(default=100, ge=1, le=100)


class SqlError(Message):
    kind: Literal["not_select", "forbidden", "invalid", "timeout", "runtime"]
    message: str
    suggestion: str | None = None


class TextFilter(Message):
    """A condition such as `district.A3 = 'Prague'`, found in the query text."""

    table: str
    column: str
    value: str


class RunResponse(Message):
    """Either `error` is set, or the rows are valid."""

    error: SqlError | None = None
    columns: list[str] = []
    rows: list[list[Cell]] = []
    truncated: bool = False
    filters: list[TextFilter] = []
    elapsed_ms: float = 0
