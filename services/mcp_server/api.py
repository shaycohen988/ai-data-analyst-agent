"""MCP server: lets other AI apps use the warehouse through three read-only tools.

It holds no rules of its own. The SQL service checks every query, whoever sends it.
"""

import os

import httpx2
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from starlette.applications import Starlette

from contracts import Message
from contracts.retrieval import SearchRequest, SearchResponse, ValuesRequest, ValuesResponse
from contracts.sql import RunRequest, RunResponse

INSTRUCTIONS = """\
Answers questions from a SQLite database. Start with search_knowledge to see the tables, use \
lookup_values when you are not sure how a value is spelled, then use run_query."""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def create_server(retrieval: httpx2.AsyncClient, database: httpx2.AsyncClient) -> MCPServer:
    server = MCPServer("warehouse", instructions=INSTRUCTIONS)

    @server.tool(annotations=READ_ONLY)
    async def search_knowledge(query: str) -> SearchResponse:
        """Find the tables and business definitions that match some words."""
        data = await _post(retrieval, "/search", SearchRequest(query=query))
        return SearchResponse.model_validate(data)

    @server.tool(annotations=READ_ONLY)
    async def lookup_values(text: str, table: str = "", column: str = "") -> ValuesResponse:
        """Find how a text value is really spelled in the database."""
        request = ValuesRequest(text=text, table=table or None, column=column or None)
        return ValuesResponse.model_validate(await _post(retrieval, "/values", request))

    @server.tool(annotations=READ_ONLY)
    async def run_query(sql: str) -> RunResponse:
        """Run one SQLite SELECT query. Returns up to 100 rows, or the error and a hint."""
        return RunResponse.model_validate(await _post(database, "/run", RunRequest(sql=sql)))

    return server


async def _post(client: httpx2.AsyncClient, path: str, request: Message) -> dict:
    response = await client.post(path, json=request.model_dump())
    response.raise_for_status()
    return response.json()


def app() -> Starlette:
    env = os.environ
    server = create_server(
        httpx2.AsyncClient(base_url=env.get("RETRIEVAL_URL", "http://retrieval:8000"), timeout=10),
        httpx2.AsyncClient(base_url=env.get("SQL_URL", "http://sql:8000"), timeout=15),
    )
    # By default the library accepts only requests addressed to this machine, which stops web
    # pages from reaching the server through a manipulated domain name.
    return server.streamable_http_app(stateless_http=True)
