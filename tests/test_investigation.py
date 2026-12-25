from tests.fake_model.server import DEMO, _finish

QUESTION = "What separates orders that are returned: product category, or delivery time?"
BY_STATUS = "SELECT status, count(*) AS orders FROM orders GROUP BY status"


def finish(*claims, answer="Delivered", conclusion="Most orders were delivered."):
    claims = [{"text": text, "query": query} for text, query in claims]
    return ("finish", {"answer": answer, "conclusion": conclusion, "claims": claims})


def investigate(lab, replies, **options):
    return lab.ask("What happens to most orders?", replies, mode="investigation", **options)


def test_full_investigation(lab):
    def last(messages):
        return _finish(messages)

    script = DEMO[QUESTION]

    # The last reply depends on the results, so it is produced from what the model was sent.
    class Script(list):
        def __iter__(self):
            yield from script
            yield last(lab.requests[-1]["messages"])

    steps, answer = lab.ask(QUESTION, Script(), mode="investigation")
    tools = [step.tool for step in steps]
    assert tools == ["search", "make_plan", "run_query", "run_query", "make_chart", "finish"]
    assert answer.status == "answered"
    assert answer.short_answer == "Delivery time"
    assert [claim.query for claim in answer.claims] == ["q1", "q2"]
    assert answer.charts[0].type == "bar"
    assert [query.id for query in answer.queries] == ["q1", "q2"]


def test_unsupported_claim_goes_back_once_then_is_removed(lab):
    bad = finish(("Nearly 9,999 orders were delivered.", "q1"), ("D is the most common.", "q1"))
    steps, answer = investigate(lab, [("run_query", {"sql": BY_STATUS}), bad, bad])
    assert "9,999 not found in q1" in steps[2].result
    assert [claim.text for claim in answer.claims] == ["D is the most common."]
    assert answer.removed_claims == 1


def test_claim_must_name_a_real_result(lab):
    bad = finish(("D is the most common.", "q7"))
    steps, answer = investigate(lab, [("run_query", {"sql": BY_STATUS}), bad, bad])
    assert "there is no result q7. Results so far: q1." in steps[2].result
    assert answer.failure == "no_supported_claims"


def test_invented_number_in_the_conclusion_is_dropped(lab):
    bad = finish(("D is the most common.", "q1"), conclusion="It is 77.7% of orders.")
    _, answer = investigate(lab, [("run_query", {"sql": BY_STATUS}), bad, bad])
    assert answer.text == "D is the most common."


def test_result_of_a_filter_on_a_missing_value_comes_with_a_warning(lab):
    def in_city(city):
        return ("run_query", {"sql": f"SELECT count(*) AS n FROM customers WHERE city = '{city}'"})

    done = finish(("Customers live in München.", "q2"), conclusion="They do.")
    steps, answer = investigate(lab, [in_city("Munich"), in_city("München"), done])
    assert steps[1].result.startswith("Result q1, 1 row:")
    assert "No row has customers.city = 'Munich'." in steps[1].result
    assert "Closest stored values: 'München'" in steps[1].result
    assert "No row has" not in steps[2].result
    assert answer.status == "answered"


def test_chart_that_does_not_fit_is_explained(lab):
    chart = {"query": "q1", "type": "line", "x": "status", "y": "orders", "title": "Orders"}
    steps, _ = investigate(
        lab,
        [
            ("run_query", {"sql": BY_STATUS}),
            ("make_chart", chart),
            ("make_chart", chart | {"type": "bar"}),
            finish(("D is the most common.", "q1")),
        ],
    )
    assert "Use a bar chart" in steps[2].result
    assert steps[3].ok


def test_pipeline_writes_every_query_up_front(lab):
    steps, answer = investigate(
        lab,
        [
            ("write_queries", {"queries": [{"purpose": "Count by status", "sql": BY_STATUS}]}),
            finish(("D is the most common.", "q1")),
        ],
        system="pipeline",
    )
    assert [step.tool for step in steps] == ["search", "write_queries", "gate", "finish"]
    assert answer.status == "answered"
