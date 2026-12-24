"""API of the Retrieval service."""

from pydantic import BaseModel, Field


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2_000)
    tables: int = Field(default=5, ge=0, le=20)
    definitions: int = Field(default=3, ge=0, le=10)


class Table(BaseModel):
    name: str
    schema_text: str
    linked: bool = Field(default=False, description="Added because a matching table links to it")


class Definition(BaseModel):
    id: int
    text: str


class SearchResponse(BaseModel):
    tables: list[Table] = []
    definitions: list[Definition] = []


class ValuesRequest(BaseModel):
    text: str = Field(min_length=1, max_length=200)
    table: str | None = None
    column: str | None = None
    limit: int = Field(default=5, ge=1, le=20)


class ValueMatch(BaseModel):
    table: str
    column: str
    value: str


class ValuesResponse(BaseModel):
    matches: list[ValueMatch] = Field(default=[], description="Closest first")
    exact: bool = Field(default=False, description="One of the matches equals the text exactly")
    indexed: bool = Field(default=True, description="False if the requested column has no index")
