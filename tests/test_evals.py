"""The grader decides every number in the results, so it is tested like the services are."""

import json
import sqlite3
import sys
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from evals import dataset, run
from evals.dataset import Question
from evals.grade import Grader
from evals.report import render
from evals.reword import kept
from evals.search import FirstVersion, judge, needed_tables
from evals.statistics import interval, mcnemar
from services.agent.api import create_app


@pytest.fixture
def grader(tmp_path) -> Grader:
    path = tmp_path / "small.db"
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE t (a, b); INSERT INTO t VALUES (1, 'x'), (2, 'y'), (3, NULL);")
    db.close()
    return Grader(path, timeout_seconds=0.5)


@pytest.mark.parametrize(
    ("sql", "outcome"),
    [
        ("SELECT a, b FROM t ORDER BY a DESC", "correct"),  # Row order does not matter.
        ("SELECT a, b FROM t UNION ALL SELECT a, b FROM t", "correct"),  # Nor do duplicates.
        ("SELECT a * 1.0, b FROM t", "correct"),  # 1 and 1.0 are equal.
        ("SELECT b, a FROM t", "wrong"),  # Column order matters.
        ("SELECT a FROM t", "wrong"),
        ("SELECT a, coalesce(b, '') FROM t", "wrong"),  # NULL is not an empty text.
        ("SELECT nope FROM t", "wrong"),
        (
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT i FROM n",
            "wrong",
        ),
        (None, "no answer"),
    ],
)
def test_grading_rule(grader, sql, outcome):
    assert grader.grade(sql, "SELECT a, b FROM t") == outcome


def test_broken_reference_stops_the_run(grader):
    with pytest.raises(sqlite3.Error):
        grader.grade("SELECT 1", "SELECT nope FROM t")


def test_interval_matches_published_values():
    low, high = interval(45, 100)
    assert (round(low, 3), round(high, 3)) == (0.356, 0.548)
    assert interval(0, 10)[0] == pytest.approx(0, abs=1e-9)


def test_mcnemar_matches_a_sign_test_done_by_hand():
    assert mcnemar(0, 5) == pytest.approx(2 / 32)
    assert mcnemar(3, 3) == 1
    assert mcnemar(0, 0) == 1


def record(id_, outcome):
    usage = {"model_calls": 1, "prompt_tokens": 10, "completion_tokens": 5}
    return {
        "id": id_,
        "outcome": outcome,
        "elapsed_ms": 1000,
        "usage": usage,
        "invalid_calls": 0,
    }


def test_report_compares_runs_question_by_question():
    first = [record("1", "correct"), record("2", "wrong"), record("3", "no answer")]
    second = [record("1", "correct"), record("2", "correct"), record("3", "correct")]
    report = render({"a": first, "b": second})
    assert "| a | 3 | 33.3% |" in report
    assert "| a vs b | 0 | 2 | 0.500 (inconclusive) |" in report


def test_search_is_right_only_if_nothing_is_missing(index):
    sql = "WITH late AS (SELECT * FROM orders) SELECT count(*) FROM late JOIN customers USING (id)"
    assert needed_tables(sql) == {"orders", "customers"}
    definition = "active customer refers to customers.status = 'A'"
    question = Question("1", "shop", "How many active customers are there?", definition, sql)
    tables, found, size = judge(index.search(question.text), question)
    assert (tables, found) == (True, True)
    assert size > 1_000
    assert judge(index.search(question.text, tables=0), question)[:2] == (False, True)
    assert judge(index.search(question.text, definitions=0), question)[:2] == (True, False)


def test_the_first_version_knew_only_names(index):
    first = FirstVersion(index)
    assert [t.name for t in first.search("complaints").tables] == []  # A word from a description.
    assert "returns" in [t.name for t in first.search("return reason").tables]
    assert first.search("what is the").tables == []


def test_a_question_counts_as_reworded_only_if_ordinary_words_change():
    original = "List the names of events in Paris with an attendance over 20."
    assert kept(original, original) == (["names", "events", "attendance", "over"], 1)
    assert kept(original, "Which events in Paris drew more than 20 people?") == (["events"], 0.25)
    assert kept("Who is Batman?", "Who is Batman?") == ([], 0)  # Nothing in it can change.


DECLINE = ("decline", {"reason": "No data."})


@pytest.fixture
def evaluate(lab, tmp_path, monkeypatch):
    """Runs the runner on three questions, against a model that replies as told.

    Returns the agent service that was asked.
    """
    questions = [Question(id_, "shop", f"Question {id_}?", "", "SELECT 1") for id_ in "123"]
    monkeypatch.setattr(run, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(dataset, "load", lambda _split: questions)
    monkeypatch.setattr(dataset, "checksum", lambda: "none")
    monkeypatch.setattr(sys, "argv", ["run", "dev", "--system", "agent", "--name", "small"])

    def start(reply) -> TestClient:
        service = TestClient(create_app(lab.clients(reply), lab.traces, "bird"))
        monkeypatch.setattr(run, "httpx2", SimpleNamespace(Client=lambda **_options: service))
        run.main()
        return service

    return start


def test_the_runner_marks_its_requests_as_evaluation(evaluate):
    service = evaluate(lambda _body: DECLINE)
    page = service.get("/metrics").text
    assert 'source="evaluation"' in page
    assert 'source="user"' not in page


def test_a_run_started_again_skips_the_questions_that_have_an_answer(evaluate, tmp_path):
    replies = iter([DECLINE, 503])  # The model server stops during the second question.
    with pytest.raises(SystemExit, match="Stopped at question 2"):
        evaluate(lambda _body: next(replies))

    asked = []
    evaluate(lambda body: asked.append(body["messages"][1]["content"]) or DECLINE)
    assert [text.rpartition("Question: ")[2] for text in asked] == ["Question 2?", "Question 3?"]
    lines = (tmp_path / "runs" / "small.jsonl").read_text("utf-8").splitlines()
    assert [json.loads(line)["id"] for line in lines] == ["1", "2", "3"]
