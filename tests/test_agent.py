"""The rules that code enforces on the agent, whatever the model does."""

import json

import httpx2
import pytest

from contracts.retrieval import SearchResponse, Table
from services.agent.clients import RetrievalClient, SqlClient

MUNICH = "SELECT count(*) AS customers FROM customers WHERE city = '{}'"
COUNT = "SELECT count(*) AS n FROM orders WHERE status = '{}'"


def unreachable(_request):
    raise httpx2.ConnectError("refused")


def tool_names(steps):
    return [step.tool for step in steps]


def test_wrong_spelling_is_caught_and_corrected(lab):
    steps, answer = lab.ask(
        "How many customers live in Munich?",
        [
            ("submit", {"sql": MUNICH.format("Munich")}),
            ("submit", {"sql": MUNICH.format("München")}),
            "39 customers live in Munich.",
        ],
    )
    assert tool_names(steps) == ["search", "submit", "submit"]
    assert "Closest stored values: 'München'" in steps[1].result
    assert answer.status == "answered"
    assert answer.queries[0].sql == MUNICH.format("München")
    assert answer.charts[0].type == "number"


def test_soft_warning_is_given_once(lab):
    sql = MUNICH.format("Atlantis")
    steps, answer = lab.ask(
        "How many customers live in Atlantis?",
        [("submit", {"sql": sql}), ("submit", {"sql": sql}), "0 customers live in Atlantis."],
    )
    assert [step.ok for step in steps[1:]] == [False, True]
    assert answer.text == "0 customers live in Atlantis."


@pytest.mark.parametrize(("letter", "count"), [("S", 0), ("K", 20)])
def test_customers_by_first_letter(lab, warehouse, letter, count):
    """No sample customer starts with S, so "none" is right. K shows that the filter works."""
    names = [name for (name,) in warehouse.run("SELECT name FROM customers", 1000).rows]
    expected = [name for name in names if name.upper().startswith(letter)]
    assert (len(names), len(expected)) == (300, count)

    submit = ("submit", {"sql": f"SELECT name FROM customers WHERE name LIKE '{letter}%'"})
    text = "Katja Dubois is one of them." if count else "No customers found."
    # An empty result has to be submitted twice.
    steps, answer = lab.ask(
        f"list all customers with {letter} is the beginning of the name",
        [submit, text] if count else [submit, submit, text],
    )
    assert [step.ok for step in steps[1:]] == ([True] if count else [False, True])
    assert (answer.status, answer.text) == ("answered", text)
    assert sorted(name for (name,) in answer.queries[0].rows) == sorted(expected)


def test_bad_query_never_becomes_an_answer(lab):
    replies = [("submit", {"sql": f"SELECT nope{n} FROM orders"}) for n in range(8)]
    steps, answer = lab.ask("How many orders are there?", replies)
    assert all("no such column" in step.result for step in steps[1:])
    assert (answer.status, answer.failure) == ("failed", "step_limit")
    assert answer.queries == []


def test_the_model_is_told_when_steps_run_out(lab):
    replies = [("run_query", {"sql": f"SELECT {n}"}) for n in range(8)]
    lab.ask("How many orders are there?", replies)
    assert "Steps left: 1. Finish now." in lab.requests[-1]["messages"][-1]["content"]


def test_repeated_call_gets_one_warning_then_ends(lab):
    call = ("run_query", {"sql": "SELECT 1"})
    steps, answer = lab.ask("How many orders are there?", [call, call, call])
    assert "already made this exact call" in steps[2].result
    assert answer.failure == "repeated_call"


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (("drop_table", {}), "There is no tool 'drop_table'"),
        (("finish", {}), "There is no tool 'finish'"),  # Only for investigations.
        (("submit", {}), "sql: Field required"),
        (("submit", "{not json"), "Invalid JSON"),
        ("I think the answer is 7.", "must call one of the tools"),
    ],
)
def test_invalid_call_costs_a_step_and_is_explained(lab, reply, message):
    steps, answer = lab.ask(
        "How many orders are there?", [reply, ("decline", {"reason": "Not possible."})]
    )
    assert message in steps[1].result
    assert answer.invalid_calls == 1
    assert answer.status == "declined"


def test_search_says_when_nothing_is_new(lab):
    steps, _ = lab.ask(
        "How many customers are there?",
        [("find_tables", {"query": "customers"}), ("decline", {"reason": "Not needed."})],
    )
    assert "Nothing new. The whole database is already shown above." in steps[1].result
    assert "call decline" in steps[1].result


def test_declining_gives_the_reason(lab):
    steps, answer = lab.ask(
        "Who took sick leave?", [("decline", {"reason": "There is no data about employees."})]
    )
    assert answer.status == "declined"
    assert answer.text == "There is no data about employees."


def test_invented_number_is_replaced_by_fixed_text(lab):
    _, answer = lab.ask(
        "How many orders were cancelled?",
        [("submit", {"sql": COUNT.format("X")}), "About 5,000 orders were cancelled."],
    )
    count = answer.queries[0].rows[0][0]
    assert answer.text == f"The answer is {count}."


def test_search_down_at_the_start_fails_without_asking_the_model(lab):
    lab.retrieval = RetrievalClient(
        httpx2.Client(transport=httpx2.MockTransport(unreachable), base_url="http://retrieval")
    )
    steps, answer = lab.ask("How many orders are there?", [])
    assert (answer.failure, steps, lab.requests) == ("search_unavailable", [], [])


def test_search_down_later_does_not_stop_the_run(lab):
    working = lab.retrieval.http
    calls = []

    def first_call_only(request):
        calls.append(request.url.path)
        if len(calls) > 1:
            raise httpx2.ConnectError("refused")
        response = working.post(request.url.path, json=json.loads(request.content))
        return httpx2.Response(200, json=response.json())

    lab.retrieval = RetrievalClient(
        httpx2.Client(transport=httpx2.MockTransport(first_call_only), base_url="http://retrieval")
    )
    steps, answer = lab.ask(
        "How many orders were delivered?",
        [
            ("find_values", {"text": "delivered"}),
            ("submit", {"sql": COUNT.format("D")}),
            "Many orders were delivered.",
        ],
    )
    assert "Search is unavailable" in steps[1].result
    assert answer.status == "answered"


def test_database_down_fails_and_shows_no_query(lab):
    lab.sql = SqlClient(
        httpx2.Client(transport=httpx2.MockTransport(unreachable), base_url="http://sql")
    )
    _, answer = lab.ask("How many orders are there?", [("submit", {"sql": COUNT.format("D")})])
    assert answer.failure == "sql_unavailable"
    assert answer.queries == []


def test_a_service_gets_one_retry(lab):
    working, calls = lab.sql.http, []

    def fail_once(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx2.Response(503)
        response = working.post("/run", json=json.loads(request.content))
        return httpx2.Response(200, json=response.json())

    lab.sql = SqlClient(
        httpx2.Client(transport=httpx2.MockTransport(fail_once), base_url="http://sql")
    )
    _, answer = lab.ask(
        "How many orders were delivered?", [("submit", {"sql": COUNT.format("D")}), "Many."]
    )
    assert answer.status == "answered"


def test_every_step_is_traced_under_one_id(lab):
    _, answer = lab.ask("Who took sick leave?", [("decline", {"reason": "No data."})])
    trace = lab.trace()
    assert [r["event"] for r in trace] == ["request", "step", "model", "step", "answer"]
    assert {record["trace_id"] for record in trace} == {answer.trace_id}


def test_the_model_always_runs_at_temperature_0(lab):
    lab.ask("Who?", [("decline", {"reason": "No data."})])
    assert [request["temperature"] for request in lab.requests] == [0]


def test_only_the_agent_sees_the_names_of_the_other_tables(lab):
    shown = Table(name="orders", schema_text="CREATE TABLE orders ( -- 2000 rows\n);")
    context = SearchResponse(tables=[shown], all_tables=["customers", "orders", "returns"])
    lab.ask("Who?", [("decline", {"reason": "Enough."})], settings={"context": context})
    lab.ask("Who?", ["```sql\nSELECT 1\n```"], system="single", settings={"context": context})
    agent, single = (request["messages"][1]["content"] for request in lab.requests[:2])
    assert "find_tables: customers, returns\n" in agent
    assert "returns" not in single
