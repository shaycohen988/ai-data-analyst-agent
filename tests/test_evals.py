"""The grader decides every number in the results, so it is tested like the services are."""

import sqlite3

import pytest

from evals.grade import Grader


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
