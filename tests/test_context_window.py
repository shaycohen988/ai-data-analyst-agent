"""The agent's conversation stays within the context window of the model."""

import json

import pytest

from contracts.retrieval import SearchResponse, Table

ROOM = 24_576 - 2_048  # The default window, without the part reserved for the reply.


def tokenizer(characters_per_token):
    """Counts the prompt as a model server does. Wide results measured 2.1, schemas 3.1."""

    def count(body):
        text = json.dumps([body["messages"], body.get("tools")], ensure_ascii=False)
        return round(len(text) / characters_per_token)

    return count


def wide(number, columns=12, rows=20):
    """A query whose result has about 90 characters in every cell."""
    cells = ", ".join(f"printf('%090d', order_id + {number}) AS c{n}" for n in range(columns))
    return ("run_query", {"sql": f"SELECT {cells} FROM orders ORDER BY order_id LIMIT {rows}"})


FIND = ("find_tables", {"query": "orders"})
SCHEMA = "CREATE TABLE orders"


def crowded(tokens):
    """A first message of about this size, which leaves the shop's own tables to be found."""
    padding = Table(name="padding", schema_text="x " * round(tokens * 2.1 / 2))
    return {"context": SearchResponse(tables=[padding], all_tables=["padding", "orders"])}


def finish(text, query):
    claims = [{"text": text, "query": query}]
    return ("finish", {"answer": "Done", "conclusion": "The orders were read.", "claims": claims})


def investigate(lab, replies, **options):
    return lab.ask("What happens to most orders?", replies, mode="investigation", **options)


def shortened(lab):
    return [event for event in lab.trace() if event["event"] == "shortened"]


def results(request):
    """What the tools returned, as the model saw it in this request."""
    return [m["content"] for m in request["messages"] if m["role"] == "tool"]


@pytest.mark.parametrize("characters_per_token", [2.1, 3.1])
def test_a_long_investigation_never_exceeds_the_window(lab, characters_per_token):
    lab.count_prompt = tokenizer(characters_per_token)
    queries = [wide(number) for number in range(10)]
    _, answer = investigate(lab, [*queries, finish("The orders were read.", "q10")])
    assert answer.status == "answered"
    assert max(map(lab.count_prompt, lab.requests)) <= ROOM


def test_a_result_that_is_too_wide_by_itself_keeps_the_rows_that_fit(lab):
    lab.count_prompt = tokenizer(2.1)
    submit = ("submit", {"sql": "SELECT count(*) AS n FROM orders"})
    _, answer = lab.ask("How many orders?", [wide(0, columns=30), submit, "There are 2,000."])
    assert answer.status == "answered"
    _, asked_again, _ = lab.requests
    assert lab.count_prompt(asked_again) <= ROOM
    title, names, *rows, note = asked_again["messages"][-1]["content"].splitlines()
    assert title == "Result q1, 20 rows:"
    assert names.split(" | ") == [f"c{n}" for n in range(30)]
    assert 10 <= len(rows) < 20  # One row takes about 1,350 tokens.
    assert note == f"(shortened to save space, rows still shown: {len(rows)})"


def test_a_run_below_the_limit_sends_every_result_in_full(lab):
    lab.count_prompt = tokenizer(2.1)
    steps, _ = investigate(lab, [wide(0), wide(1, 2), finish("The orders were read.", "q1")])
    assert results(lab.requests[-1]) == [step.result for step in steps[1:3]]
    assert not shortened(lab)


def test_each_shortening_is_one_event_in_the_trace(lab):
    lab.count_prompt = tokenizer(2.1)
    queries = [wide(number, columns=4) for number in range(7)]
    steps, _ = investigate(lab, [*queries, finish("The orders were read.", "q7")])
    (event,) = shortened(lab)
    assert event["queries"] == ["q1", "q2", "q3"]
    assert event["tokens_before"] > ROOM
    assert event["tokens_after"] <= 0.6 * 24_576
    # Nobody else notices. The page shows the steps in full.
    assert all(len(step.result.splitlines()) == 22 for step in steps[1:8])


def test_an_old_result_keeps_its_columns_and_first_rows(lab):
    lab.count_prompt = tokenizer(2.1)
    queries = [wide(number, columns=4) for number in range(7)]
    steps, _ = investigate(lab, [*queries, finish("The orders were read.", "q7")])
    now, before = results(lab.requests[-1])[0].splitlines(), steps[1].result.splitlines()
    assert now[:-1] == before[:5]  # The number of rows, the columns and 3 rows.
    assert now[-1] == "(shortened to save space, rows still shown: 3)"


def test_a_claim_may_use_a_row_that_the_model_no_longer_sees(lab):
    lab.count_prompt = tokenizer(2.1)
    ids = ("run_query", {"sql": "SELECT order_id, 7000 + order_id AS n FROM orders LIMIT 20"})
    queries = [ids, *(wide(number, columns=4) for number in range(7))]
    _, answer = investigate(lab, [*queries, finish("One order has 7,015.", "q1")])
    assert "7015" not in results(lab.requests[-1])[0]
    assert [claim.text for claim in answer.claims] == ["One order has 7,015."]
    assert len(answer.queries[0].rows) == 20


def test_a_server_that_reports_no_usage_is_estimated(lab):
    lab.count_prompt = lambda body: None
    queries = [wide(number) for number in range(8)]
    _, answer = investigate(lab, [*queries, finish("The orders were read.", "q8")])
    assert answer.status == "answered"
    assert shortened(lab)
    assert max(map(tokenizer(2.1), lab.requests)) <= ROOM


def test_schemas_stay_while_shortening_results_is_enough(lab):
    lab.count_prompt = tokenizer(2.1)
    queries = [wide(number, columns=4) for number in range(7)]
    replies = [FIND, *queries, finish("The orders were read.", "q7")]
    investigate(lab, replies, settings=crowded(0))
    assert [event["tables"] for event in shortened(lab)] == [[]]
    assert SCHEMA in results(lab.requests[-1])[0]


def test_schemas_stay_if_the_prompt_fits_although_it_is_still_large(lab):
    """The first message alone can take more than the 60% that shortening aims for."""
    lab.count_prompt = tokenizer(2.1)
    replies = [FIND, wide(0, 4), wide(1, 4), finish("The orders were read.", "q2")]
    investigate(lab, replies, settings=crowded(13_000))
    (event,) = shortened(lab)
    assert (event["queries"], event["tables"]) == (["q1"], [])
    assert 0.6 * 24_576 < event["tokens_after"] <= ROOM
    assert SCHEMA in results(lab.requests[-1])[0]


def test_schemas_go_after_every_result_that_may_be_shortened(lab):
    lab.count_prompt = tokenizer(2.1)
    replies = [FIND, wide(0, 4), wide(1, 4), wide(2), finish("The orders were read.", "q3")]
    investigate(lab, replies, settings=crowded(7_000))
    (event,) = shortened(lab)
    assert event["queries"] == ["q1", "q2"]
    assert "orders" in event["tables"]
    schema, *_, newest = results(lab.requests[-1])
    assert SCHEMA not in schema
    assert "orders" in schema
    assert len(newest.splitlines()) == 22


def test_a_table_can_be_found_again_after_its_schema_was_shortened(lab):
    lab.count_prompt = tokenizer(2.1)
    other = ("find_tables", {"query": "orders and returns"})
    queries = [wide(0, 4), wide(1, 4), wide(2)]
    replies = [FIND, *queries, other, finish("The orders were read.", "q3")]
    _, answer = investigate(lab, replies, settings=crowded(7_000))
    first, *_, last = results(lab.requests[-1])
    assert SCHEMA not in first
    assert SCHEMA in last
    # The answer still lists every table once.
    assert sorted(answer.tables) == sorted({"padding", *answer.tables})
    assert "orders" in answer.tables


@pytest.mark.parametrize("call", [FIND, wide(0, 4)])
def test_a_shortened_call_works_once_more_and_then_counts_as_a_loop(lab, call):
    lab.count_prompt = tokenizer(2.1)
    others = [other for other in [FIND, wide(0, 4), wide(1, 4), wide(2)] if other != call]
    replies = [call, *others, call, call, finish("The orders were read.", "q3")]
    steps, answer = investigate(lab, replies, settings=crowded(7_000))
    original, again, warned = steps[1], steps[5], steps[6]
    assert original.ok and again.ok
    assert len(again.result.splitlines()) >= 22
    assert "already made this exact call" in warned.result
    assert answer.status == "answered"


def test_the_opening_the_plan_and_the_last_step_stay_whole(lab):
    lab.count_prompt = tokenizer(2.1)
    plan = ("make_plan", {"steps": [f"Compare the orders in part {n}" for n in range(8)]})
    queries = [wide(number, columns=4) for number in range(7)]
    replies = [plan, *queries, finish("The orders were read.", "q7")]
    steps, _ = investigate(lab, replies)
    assert shortened(lab)
    first, last = lab.requests[0]["messages"], lab.requests[-1]["messages"]
    assert last[:2] == first
    assert results(lab.requests[-1])[0] == steps[1].result  # The plan.
    for step, request in zip(steps[1:], lab.requests[1:], strict=False):
        assert results(request)[-1] == step.result


def test_a_prompt_that_cannot_be_shortened_is_sent_anyway(lab):
    lab.count_prompt = tokenizer(2.1)
    replies = [wide(0), finish("The orders were read.", "q1")]
    _, answer = investigate(lab, replies, settings=crowded(24_000))
    assert min(map(lab.count_prompt, lab.requests)) > ROOM
    assert answer.status == "answered"


def test_the_window_is_a_setting(lab):
    lab.options = {"context_tokens": 8_192}
    lab.count_prompt = tokenizer(2.1)
    queries = [wide(number, columns=4) for number in range(3)]
    _, answer = investigate(lab, [*queries, finish("The orders were read.", "q3")])
    assert answer.status == "answered"
    assert max(map(lab.count_prompt, lab.requests)) <= 8_192 - 2_048


def test_a_search_that_found_nothing_new_works_again_once_the_schema_is_gone(lab):
    """It pointed at a schema above, which the model can no longer see."""
    lab.count_prompt = tokenizer(2.1)
    same = [("find_tables", {"query": query}) for query in ("orders", "order", "orders placed")]
    queries = [wide(0, 4), wide(1, 4), wide(2)]
    replies = [*same, *queries, same[-1], finish("The orders were read.", "q3")]
    steps, answer = investigate(lab, replies, settings=crowded(7_000))
    assert "Nothing new" in steps[3].result
    assert SCHEMA in steps[7].result
    assert answer.status == "answered"


def test_a_small_result_stays_whole_if_the_first_message_seems_too_long(lab):
    """Without usage, a long first message is only estimated. Really, it may fit."""
    lab.count_prompt = lambda body: None
    small = ("run_query", {"sql": "SELECT order_id, status FROM orders LIMIT 20"})
    replies = [small, wide(0, 30), finish("The orders were read.", "q1")]
    steps, _ = investigate(lab, replies, settings=crowded(24_000))
    assert results(lab.requests[1])[-1] == steps[1].result
    # A result that is too big by itself is still cut.
    *rows, note = results(lab.requests[2])[-1].splitlines()[2:]
    assert 3 <= len(rows) < 20
    assert note.startswith("(shortened")


def test_a_call_is_not_allowed_a_third_time_even_if_shortened_again(lab):
    lab.count_prompt = tokenizer(2.1)
    call, fill = wide(0, 4), [wide(number, 4) for number in range(1, 15)]
    replies = [call, *fill[:7], call, *fill[7:], call, finish("The orders were read.", "q1")]
    steps, _ = investigate(lab, replies)
    assert steps[9].ok
    assert "(shortened" in results(lab.requests[-1])[8]
    assert "already made this exact call" in steps[17].result
