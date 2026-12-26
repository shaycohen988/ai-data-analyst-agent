"""API of the Retrieval service."""

from pydantic import Field

from contracts import Message


class SearchRequest(Message):
    query: str = Field(min_length=1, max_length=2_000)
    tables: int = Field(default=4, ge=0, le=20)
    definitions: int = Field(default=5, ge=0, le=10)


class Table(Message):
    name: str
    schema_text: str
    linked: bool = Field(default=False, description="Added because a matching table links to it")


class Definition(Message):
    id: int
    text: str


class SearchResponse(Message):
    tables: list[Table] = []
    definitions: list[Definition] = []
    all_tables: list[str] = Field(default=[], description="The name of every table there is")


class ValuesRequest(Message):
    text: str = Field(min_length=1, max_length=200)
    table: str | None = None
    column: str | None = None
    limit: int = Field(default=5, ge=1, le=20)


class ValueMatch(Message):
    table: str
    column: str
    value: str


class ValuesResponse(Message):
    matches: list[ValueMatch] = Field(default=[], description="Closest first")
    exact: bool = Field(default=False, description="One of the matches equals the text exactly")
    indexed: bool = Field(
        default=True, description="False if the column has no index, or the text is too long for it"
    )
