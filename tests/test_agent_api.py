"""The HTTP side of the agent service: streaming, users who leave, and metrics."""

import asyncio
import json

import httpx2
import pytest
from prometheus_client.parser import text_string_to_metric_families

from services.agent.api import create_app

QUESTION = {"question": "Who took sick leave?"}


@pytest.fixture
def service(lab):
    clients = lab.clients(lambda _body: ("decline", {"reason": "No data."}))
    return create_app(clients, lab.traces, "sample")


async def post(service, body: dict) -> httpx2.Response:
    transport = httpx2.ASGITransport(service)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        return await asyncio.wait_for(client.post("/ask", json=body), timeout=3)


async def get(service, path: str) -> httpx2.Response:
    transport = httpx2.ASGITransport(service)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


def metric(service, name: str, **labels: str) -> float:
    """The total of all samples that carry these labels."""
    page = asyncio.run(get(service, "/metrics")).raise_for_status().text
    samples = [s for family in text_string_to_metric_families(page) for s in family.samples]
    return sum(s.value for s in samples if s.name == name and labels.items() <= s.labels.items())


async def leave_after_first_event(service) -> BaseException:
    body = json.dumps(QUESTION).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "path": "/ask",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
    }

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        if message["type"] == "http.response.body":
            raise OSError("the user closed the page")

    with pytest.raises(Exception) as error:  # noqa: B017 - the server's own disconnect error
        await service(scope, receive, send)
    return error.value


def test_streams_steps_and_then_the_answer(service):
    response = asyncio.run(post(service, QUESTION))
    names = [line for line in response.text.splitlines() if line.startswith("event: ")]
    assert names == ["event: step", "event: step", "event: answer"]


def test_a_user_who_leaves_does_not_block_the_next_one(service, lab):
    async def scenario():
        # Holding the error keeps the abandoned run in memory, so Python cannot clean it up by
        # luck. The service has to do it.
        error = await leave_after_first_event(service)
        response = await post(service, QUESTION)
        assert error
        return response

    assert "event: answer" in asyncio.run(scenario()).text
    assert "cancelled" in [record["event"] for record in lab.trace()]


def test_bad_request_is_refused_before_anything_runs(service, lab):
    body = QUESTION | {"system": "single", "mode": "investigation"}
    assert asyncio.run(post(service, body)).status_code == 422
    assert not list(lab.traces.glob("*.jsonl"))


def test_metrics_count_how_a_request_ended(service):
    asyncio.run(post(service, QUESTION))
    labels = {"system": "agent", "mode": "question", "outcome": "declined", "failure": ""}
    assert metric(service, "agent_requests_total", **labels) == 1
    assert metric(service, "agent_requests_total") == 1


def test_metrics_carry_the_reason_of_a_failure(lab):
    clients = lab.clients(lambda _body: ("run_query", {"sql": "SELECT 1"}))
    service = create_app(clients, lab.traces, "sample")
    asyncio.run(post(service, QUESTION))
    failed = {"outcome": "failed", "failure": "repeated_call"}
    assert metric(service, "agent_requests_total", **failed) == 1
    assert metric(service, "agent_requests_total") == 1


def test_metrics_count_a_user_who_leaves_once_as_cancelled(service):
    asyncio.run(leave_after_first_event(service))
    assert metric(service, "agent_requests_total", outcome="cancelled", failure="") == 1
    assert metric(service, "agent_requests_total") == 1


def test_metrics_leave_out_refused_requests(service):
    body = QUESTION | {"system": "single", "mode": "investigation"}
    assert asyncio.run(post(service, body)).status_code == 422
    assert metric(service, "agent_requests_total") == 0


def test_metrics_reveal_no_question_and_no_result(lab):
    replies = iter([("submit", {"sql": "SELECT 'Zanzibar' AS place"}), "It is Zanzibar."])
    service = create_app(lab.clients(lambda _body: next(replies)), lab.traces, "sample")
    answer = asyncio.run(post(service, {"question": "Where is Freddie from?"}))
    assert "Zanzibar" in answer.text
    page = asyncio.run(get(service, "/metrics")).text
    assert metric(service, "agent_requests_total", outcome="answered") == 1
    assert "Zanzibar" not in page
    assert "Freddie" not in page
