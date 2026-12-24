import pytest
from pydantic import ValidationError

from contracts.agent import AskRequest
from contracts.retrieval import SearchResponse, Table

GOOD = "SELECT count(*) AS n FROM customers WHERE city = 'München'"
MISSPELLED = GOOD.replace("München", "Munich")


def fenced(sql):
    return f"Here it is:\n```sql\n{sql}\n```"


def test_single_call_answers(lab):
    steps, answer = lab.ask(
        "How many customers live in Munich?", [fenced(GOOD), "Some."], system="single"
    )
    assert [step.tool for step in steps] == ["search", "write_sql", "gate", "write_answer"]
    assert answer.queries[0].sql == GOOD


def test_single_call_gets_no_second_chance(lab):
    _, answer = lab.ask("How many?", [fenced("SELECT nope FROM orders")], system="single")
    assert answer.failure == "query_rejected"


def test_pipeline_repairs_with_the_stored_spelling(lab):
    steps, answer = lab.ask(
        "How many customers live in Munich?",
        [fenced(MISSPELLED), fenced(GOOD), "Some."],
        system="pipeline",
    )
    assert "'München'" in steps[2].result
    assert answer.queries[0].sql == GOOD


def test_pipeline_stops_after_two_repairs(lab):
    replies = [fenced(f"SELECT nope{n} FROM orders") for n in range(3)]
    _, answer = lab.ask("How many?", replies, system="pipeline")
    assert answer.failure == "query_rejected"
    assert answer.usage.model_calls == 3


def test_pipeline_accepts_a_query_that_the_model_stands_by(lab):
    replies = [fenced(MISSPELLED), fenced(MISSPELLED), "None."]
    _, answer = lab.ask("How many customers live in Munich?", replies, system="pipeline")
    assert answer.queries[0].rows == [[0]]


def test_experiments_can_replace_search_and_skip_the_text(lab):
    context = SearchResponse(tables=[Table(name="customers", schema_text="CREATE TABLE c")])
    steps, answer = lab.ask(
        "How many customers live in Munich?",
        [fenced(GOOD)],
        system="single",
        settings={"context": context, "write_text": False},
    )
    assert steps[0].result == "Tables: customers"
    assert "CREATE TABLE c" in lab.requests[0]["messages"][1]["content"]
    assert answer.usage.model_calls == 1


def test_single_call_cannot_investigate():
    with pytest.raises(ValidationError):
        AskRequest(question="Why?", mode="investigation", system="single")
