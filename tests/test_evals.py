"""The grader decides every number in the results, so it is tested like the services are."""

import sqlite3

import pytest

from evals.grade import Grader
from evals.report import render
from evals.statistics import interval, mcnemar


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


def record(id_, outcome, attempt=0):
    usage = {"model_calls": 1, "prompt_tokens": 10, "completion_tokens": 5}
    return {
        "id": id_,
        "attempt": attempt,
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


def test_report_counts_only_questions_that_are_always_right():
    records = [record("1", "correct"), record("1", "wrong", 1), record("2", "correct")]
    records.append(record("2", "correct", 1))
    assert "| a | 50.0% |" in render({"a": records})
