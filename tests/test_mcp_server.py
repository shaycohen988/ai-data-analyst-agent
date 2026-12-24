import asyncio

import httpx2
import pytest
from mcp import Client

from services.mcp_server.api import create_server
from services.retrieval import api as retrieval_api
from services.sql import api as sql_api


@pytest.fixture
def call(index, warehouse):
    def connect(app):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://test")

    def call_tool(name: str, **arguments) -> dict:
        async def run():
            server = create_server(
                connect(retrieval_api.create_app(index)), connect(sql_api.create_app(warehouse))
            )
            async with Client(server) as client:
                return (await client.call_tool(name, arguments)).structured_content

        return asyncio.run(run())

    return call_tool


def test_other_apps_can_search_and_query(call):
    tables = [table["name"] for table in call("search_knowledge", query="customers")["tables"]]
    assert "customers" in tables
    assert call("lookup_values", text="Munich")["matches"][0]["value"] == "München"
    assert call("run_query", sql="SELECT count(*) FROM products")["rows"] == [[20]]


def test_the_sql_service_still_refuses_writes(call):
    assert call("run_query", sql="DROP TABLE orders")["error"]["kind"] == "not_select"
