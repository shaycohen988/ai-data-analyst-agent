"""The HTTP side of the agent service: streaming, and users who leave."""

import asyncio
import json

import httpx2
import pytest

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
