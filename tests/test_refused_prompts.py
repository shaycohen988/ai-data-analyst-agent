"""If the model server refuses a prompt, it gets the results in fewer rows, once."""

import pytest

REFUSED = 400  # What llama.cpp replies to a prompt that does not fit its context window.
NOTE = "(shortened to save space, rows still shown: 3)"


def listing(first=1, rows=20):
    """A query with one row per order, so that each row can be told apart."""
    sql = f"SELECT order_id, 'order ' || order_id AS name FROM orders WHERE order_id >= {first}"
    return ("run_query", {"sql": f"{sql} ORDER BY order_id LIMIT {rows}"})


def finish(text, query):
    claims = [{"text": text, "query": query}]
    return ("finish", {"answer": "Done", "conclusion": "The orders were read.", "claims": claims})


def investigate(lab, replies, **options):
    return lab.ask("What happens to most orders?", replies, mode="investigation", **options)


def results(request):
    """What the tools returned, as the model saw it in this request."""
    return [m["content"] for m in request["messages"] if m["role"] == "tool"]


def test_a_question_continues_with_three_rows_after_a_refusal(lab):
    submit = ("submit", {"sql": "SELECT count(*) AS n FROM orders"})
    replies = [listing(), REFUSED, submit, "There are 2,000 orders."]
    _, answer = lab.ask("How many orders are there?", replies)
    assert answer.status == "answered"
    _, refused, again, _ = lab.requests
    assert len(results(refused)[0].splitlines()) == 22
    assert results(again) == [
        f"Result q1, 20 rows:\norder_id | name\n1 | order 1\n2 | order 2\n3 | order 3\n{NOTE}"
    ]


def test_the_trace_names_the_results_that_were_shortened(lab):
    replies = [listing(), listing(rows=2), listing(21), REFUSED, finish("Order 1 was read.", "q1")]
    investigate(lab, replies)
    (event,) = [event for event in lab.trace() if event["event"] == "shortened"]
    assert event["queries"] == ["q1", "q3"]  # The second has only 2 rows, so nothing was cut.


def test_a_call_works_again_after_its_result_was_shortened(lab):
    replies = [listing(), REFUSED, listing(), listing(), finish("Order 20 was read.", "q2")]
    steps, answer = investigate(lab, replies)
    original, again, warned = steps[1:4]
    assert again.result == original.result.replace("q1", "q2")
    assert "already made this exact call" in warned.result
    assert answer.status == "answered"


def test_everything_else_stays_whole(lab):
    plan = ("make_plan", {"steps": ["Read the orders", "Compare them"]})
    find = ("find_tables", {"query": "returns"})
    typo = "SELECT * FROM orders WHERE status = 'D' OR status = 'Delivered' LIMIT 20"
    queries = [listing(), ("run_query", {"sql": typo})]
    replies = [plan, find, *queries, REFUSED, finish("The orders were read.", "q1")]
    steps, _ = investigate(lab, replies)
    *_, refused, again = (request["messages"] for request in lab.requests)
    assert len(again) == len(refused)
    changed = [n for n, message in enumerate(again) if message != refused[n]]
    assert changed == [7, 9]  # The two results, and not the opening, the plan or the schema.
    warning = steps[4].result.partition("\n\n")[2]
    assert warning.startswith("Check this first: ")
    assert again[9]["content"].endswith(f"{NOTE}\n\n{warning}")


def test_results_stay_shortened_and_new_ones_are_shown_in_full(lab):
    replies = [listing(), REFUSED, listing(21), finish("Order 1 was read.", "q1")]
    investigate(lab, replies)
    old, new = results(lab.requests[-1])
    assert len(old.splitlines()) == 6
    assert len(new.splitlines()) == 22


def test_every_refused_prompt_is_sent_once_more(lab):
    """The first time, both results are cut. The second time, only the new one is left to cut."""
    queries = [listing(), listing(21), REFUSED, listing(41), REFUSED]
    _, answer = investigate(lab, [*queries, finish("Order 1 was read.", "q1")])
    assert answer.status == "answered"
    shortened = [event["queries"] for event in lab.trace() if event["event"] == "shortened"]
    assert shortened == [["q1", "q2"], ["q3"]]
    assert all(NOTE in result for result in results(lab.requests[-1]))


def test_a_prompt_that_is_refused_twice_ends_the_run(lab):
    _, answer = investigate(lab, [listing(), REFUSED, REFUSED])
    assert (answer.status, answer.failure) == ("failed", "model_error")


@pytest.mark.parametrize("system", ["single", "pipeline", "agent"])
def test_a_first_message_that_is_refused_is_not_sent_again(lab, system):
    _, answer = lab.ask("How many orders are there?", [REFUSED], system=system)
    assert (answer.status, answer.failure) == ("failed", "model_error")


@pytest.mark.parametrize("status", [401, 429])
def test_a_refusal_for_another_reason_shortens_nothing(lab, status):
    _, answer = investigate(lab, [listing(), status])
    assert (answer.status, answer.failure) == ("failed", "model_error")


def test_a_claim_may_use_a_row_that_the_model_no_longer_sees(lab):
    replies = [listing(1_001), REFUSED, finish("The last one is order 1,020.", "q1")]
    _, answer = investigate(lab, replies)
    assert "1020" not in results(lab.requests[-1])[0]
    assert [claim.text for claim in answer.claims] == ["The last one is order 1,020."]
    assert len(answer.queries[0].rows) == 20


def test_a_report_of_the_pipeline_is_shortened_too(lab):
    queries = [listing(), listing(rows=2), listing(21)]
    planned = [{"purpose": f"Part {n}", "sql": sql["sql"]} for n, (_, sql) in enumerate(queries)]
    replies = [("write_queries", {"queries": planned}), REFUSED, finish("Order 1 was read.", "q1")]
    _, answer = investigate(lab, replies, system="pipeline")
    assert answer.status == "answered"
    assert lab.requests[-1]["messages"][-1]["content"].split("\n\n") == [
        "Question: What happens to most orders?",
        f"Result q1, 20 rows:\norder_id | name\n1 | order 1\n2 | order 2\n3 | order 3\n{NOTE}",
        "Result q2, 2 rows:\norder_id | name\n1 | order 1\n2 | order 2",
        "Result q3, 20 rows:\norder_id | name\n21 | order 21\n22 | order 22\n23 | order 23\n"
        + NOTE,
    ]


def test_a_question_that_quotes_a_result_stays_whole(lab):
    _, sql = listing()
    lines = [f"{n} | order {n}" for n in range(1, 21)]
    quoted = "\n".join(["Result q1, 20 rows:", "order_id | name", *lines])
    plan = ("write_queries", {"queries": [{"purpose": "All", "sql": sql["sql"]}]})
    replies = [plan, REFUSED, finish("Order 1 was read.", "q1")]
    lab.ask(f"Is this right?\n{quoted}", replies, mode="investigation", system="pipeline")
    question, result = lab.requests[-1]["messages"][1]["content"].split("\n\n")
    assert question == f"Question: Is this right?\n{quoted}"
    assert result.endswith(NOTE)


@pytest.mark.parametrize("system", ["pipeline", "agent"])
def test_without_a_refusal_nothing_is_shortened(lab, system):
    call, last = listing(rows=4), finish("Order 1 was read.", "q1")
    plan = ("write_queries", {"queries": [{"purpose": "All", "sql": call[1]["sql"]}]})
    investigate(lab, [plan if system == "pipeline" else call, last], system=system)
    shown = (
        "Result q1, 4 rows:\norder_id | name\n1 | order 1\n2 | order 2\n3 | order 3\n4 | order 4"
    )
    if system == "pipeline":
        shown = f"Question: What happens to most orders?\n\n{shown}"
    assert lab.requests[-1]["messages"][-1]["content"] == shown
    assert "shortened" not in [event["event"] for event in lab.trace()]
