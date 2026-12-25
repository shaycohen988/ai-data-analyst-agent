"""The HTTP side of the agent service: streaming, users who leave, and metrics."""

import asyncio
import json
import re
import threading
import time

import httpx2
import pytest
from prometheus_client.parser import text_string_to_metric_families

from services.agent.api import create_app

QUESTION = {"question": "Who took sick leave?"}


@pytest.fixture
def service(lab):
    clients = lab.clients(lambda _body: ("decline", {"reason": "No data."}))
    return create_app(clients, lab.traces, "sample")


def client(service) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(service), base_url="http://test")


async def post(service, body: dict) -> httpx2.Response:
    async with client(service) as http:
        return await asyncio.wait_for(http.post("/ask", json=body), timeout=3)


async def get(service, path: str) -> httpx2.Response:
    async with client(service) as http:
        return await http.get(path)


def metric(service, name: str, **labels: str) -> float:
    """The total of all samples that carry these labels."""
    page = asyncio.run(get(service, "/metrics")).raise_for_status().text
    samples = [s for family in text_string_to_metric_families(page) for s in family.samples]
    return sum(s.value for s in samples if s.name == name and labels.items() <= s.labels.items())


# A question as the web server hands it to the service, to control when the user leaves.
BODY = {"type": "http.request", "body": json.dumps(QUESTION).encode(), "more_body": False}
SCOPE = {
    "type": "http",
    "http_version": "1.1",
    "method": "POST",
    "path": "/ask",
    "query_string": b"",
    "headers": [(b"content-type", b"application/json")],
}


async def leave_after(service, events: int) -> BaseException:
    """The user is gone when the service sends this event. Newer servers raise an error then."""
    scope = SCOPE | {"asgi": {"version": "3.0", "spec_version": "2.4"}}

    async def receive():
        return BODY

    received = []

    async def send(message):
        if message["type"] == "http.response.body":
            received.append(message)
            if len(received) == events:
                raise OSError("the user closed the page")

    with pytest.raises(Exception) as error:  # noqa: B017 - the server's own disconnect error
        await service(scope, receive, send)
    return error.value


async def leave_during_a_call(service, asked: threading.Event, left: threading.Event) -> None:
    """The user leaves while the model is busy. Uvicorn reports that as a message."""
    scope = SCOPE | {"asgi": {"version": "3.0", "spec_version": "2.3"}}
    messages = iter([BODY, {"type": "http.disconnect"}])

    async def receive():
        message = next(messages)
        if message is not BODY:
            await asyncio.to_thread(asked.wait, 3)
            left.set()
        return message

    async def send(_message):
        pass

    await asyncio.wait_for(service(scope, receive, send), timeout=5)


def test_streams_steps_and_then_the_answer(service):
    response = asyncio.run(post(service, QUESTION))
    names = [line for line in response.text.splitlines() if line.startswith("event: ")]
    assert names == ["event: step", "event: step", "event: answer"]


def test_a_user_who_leaves_does_not_block_the_next_one(service, lab):
    async def scenario():
        # Holding the error keeps the abandoned run in memory, so Python cannot clean it up by
        # luck. The service has to do it.
        error = await leave_after(service, 1)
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
    asyncio.run(leave_after(service, 1))
    assert metric(service, "agent_requests_total", outcome="cancelled", failure="") == 1
    assert metric(service, "agent_requests_total") == 1


def test_metrics_count_a_user_who_gave_up_on_a_failing_call_as_cancelled(lab):
    asked, left = threading.Event(), threading.Event()

    def reply(_body):
        asked.set()
        left.wait(3)
        time.sleep(0.1)  # The service hears that the user has left before the call fails.
        raise ConnectionError("The model took too long.")

    service = create_app(lab.clients(reply), lab.traces, "sample")
    asyncio.run(leave_during_a_call(service, asked, left))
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


def test_metrics_show_how_long_a_run_took(service):
    response = asyncio.run(post(service, QUESTION))
    shown = json.loads(response.text.rpartition("data: ")[2])["answer"]["elapsed_ms"]
    labels = {"system": "agent", "mode": "question", "outcome": "declined"}
    assert metric(service, "agent_request_seconds_count", **labels) == 1
    assert metric(service, "agent_request_seconds_count") == 1
    seconds = metric(service, "agent_request_seconds_sum", **labels)
    assert seconds == pytest.approx(shown / 1000)  # The same time as on the web page.


def test_metrics_have_buckets_for_a_slow_model(service):
    asyncio.run(post(service, QUESTION))
    page = asyncio.run(get(service, "/metrics")).text
    limits = re.findall(r'^agent_request_seconds_bucket\{le="(.+?)"', page, re.MULTILINE)
    expected = "1 2 5 10 15 20 30 45 60 90 120 180 300 600 inf".split()
    assert [float(limit) for limit in limits] == [float(limit) for limit in expected]


def test_metrics_add_up_the_tokens_that_the_model_reported(lab):
    # The scripted model reports 10 prompt tokens and 5 completion tokens for each reply.
    replies = iter([("submit", {"sql": "SELECT 1 AS n"}), "The answer is 1."])
    service = create_app(lab.clients(lambda _body: next(replies)), lab.traces, "sample")
    asyncio.run(post(service, QUESTION))
    labels = {"system": "agent", "mode": "question"}
    assert metric(service, "agent_tokens_total", **labels, kind="prompt") == 20
    assert metric(service, "agent_tokens_total", **labels, kind="completion") == 10


def test_metrics_keep_the_tokens_of_a_user_who_leaves(service):
    asyncio.run(leave_after(service, 2))  # The second step comes from the model.
    assert metric(service, "agent_requests_total", outcome="cancelled") == 1
    assert metric(service, "agent_request_seconds_count", outcome="cancelled") == 1
    assert metric(service, "agent_tokens_total", kind="prompt") == 10
    assert metric(service, "agent_tokens_total", kind="completion") == 5


def test_metrics_split_real_use_from_evaluation(service):
    asyncio.run(post(service, QUESTION))
    for _ in range(2):
        asyncio.run(post(service, QUESTION | {"source": "evaluation"}))
    for name, of_one_request in {
        "agent_requests_total": 1,
        "agent_request_seconds_count": 1,
        "agent_tokens_total": 15,
    }.items():
        assert metric(service, name, source="user") == of_one_request
        assert metric(service, name, source="evaluation") == 2 * of_one_request
        assert metric(service, name) == 3 * of_one_request


def test_an_unknown_source_is_refused(service):
    assert asyncio.run(post(service, QUESTION | {"source": "robot"})).status_code == 422
    assert metric(service, "agent_requests_total") == 0
