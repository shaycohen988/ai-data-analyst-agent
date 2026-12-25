import json
import sys
from pathlib import Path

import openai
import pytest
from starlette.testclient import TestClient

from contracts.agent import Answer, AnswerEvent, AskRequest, Step
from jobs import prepare
from services.agent.api import answer
from services.agent.clients import Clients, ModelClient, RetrievalClient, SqlClient
from services.agent.metrics import Metrics
from services.retrieval import api as retrieval_api
from services.retrieval import embed
from services.retrieval.index import Index
from services.sql import api as sql_api
from services.sql.warehouse import Warehouse
from tests.fake_embedder import FakeEmbedder
from tests.fake_model.server import create_app


@pytest.fixture(scope="session", autouse=True)
def no_download():
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(embed, "load", FakeEmbedder)
        yield


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture(scope="session")
def built(tmp_path_factory, no_download) -> Path:
    """The sample shop, built by the real job."""
    folder = tmp_path_factory.mktemp("sample")
    arguments = ["prepare", "sample", "--warehouse", str(folder / "warehouse.db")]
    sys_argv, sys.argv = sys.argv, [*arguments, "--index", str(folder / "index.db"), "--no-model"]
    try:
        prepare.main()
    finally:
        sys.argv = sys_argv
    return folder


@pytest.fixture(scope="session")
def warehouse(built) -> Warehouse:
    return Warehouse(built / "warehouse.db", timeout_seconds=1)


@pytest.fixture(scope="session")
def index(built) -> Index:
    return Index(built / "index.db", FakeEmbedder())


class Lab:
    """All three services with their real HTTP APIs, and a model that follows a script."""

    def __init__(self, warehouse: Warehouse, index: Index, traces: Path):
        self.retrieval = RetrievalClient(TestClient(retrieval_api.create_app(index)))
        self.sql = SqlClient(TestClient(sql_api.create_app(warehouse)))
        self.traces = traces
        self.requests: list[dict] = []  # What the model was asked.
        self.options: dict = {}  # For the model client.
        self.count_prompt = lambda body: 10  # The prompt tokens that the model server reports.

    def clients(self, reply) -> Clients:
        client = openai.OpenAI(
            base_url="http://testserver/v1",
            api_key="none",
            http_client=TestClient(create_app(reply, self.count_prompt)),
            max_retries=0,
        )
        return Clients(self.retrieval, self.sql, ModelClient(client, "scripted", **self.options))

    def ask(self, question: str, replies: list, **options) -> tuple[list[Step], Answer]:
        script = iter(replies)

        def reply(body: dict):
            self.requests.append(body)
            return next(script)

        request = AskRequest(question=question, **options)
        events = list(answer(request, self.clients(reply), self.traces, Metrics()))
        assert isinstance(events[-1], AnswerEvent)
        assert not list(script), "the run ended before the script did"
        return [event.step for event in events[:-1]], events[-1].answer

    def trace(self) -> list[dict]:
        lines = next(self.traces.glob("*.jsonl")).read_text("utf-8").splitlines()
        return [json.loads(line) for line in lines]


@pytest.fixture
def lab(warehouse, index, tmp_path) -> Lab:
    return Lab(warehouse, index, tmp_path)
