"""Values over 80 characters are not in the index. That does not mean that they are missing."""

import sqlite3

import pytest

from services.retrieval.build import new_index
from services.retrieval.index import Index
from services.sql.warehouse import Warehouse
from tests.conftest import Lab

LONG = (
    "The Strange Case of the Lighthouse Keeper Who Counted Every Ship "
    "and Never Once Told Anybody the Sum"
)
LONGEST_STORED = LONG[:80]
QUERY = "SELECT count(*) AS films FROM films WHERE title = '{}'"


@pytest.fixture
def films(tmp_path, embedder) -> Lab:
    titles = [LONG, LONGEST_STORED, "Alien"]
    db = sqlite3.connect(tmp_path / "warehouse.db")
    with db:
        db.execute("CREATE TABLE films (title TEXT)")
        db.executemany("INSERT INTO films VALUES (?)", [(title,) for title in titles])
    db.close()
    with new_index(tmp_path / "index.db", embedder, {}) as index:
        index.add_values("films", "title", titles)
        index.add_table(
            source="cinema",
            name="films",
            schema_text="CREATE TABLE films (title TEXT);",
            description="",
            other_words=[],
            columns={"title": []},
            links=[],
        )
    warehouse = Warehouse(tmp_path / "warehouse.db")
    return Lab(warehouse, Index(tmp_path / "index.db", embedder), tmp_path)


def test_a_question_about_a_long_value_is_accepted_at_once(films):
    assert (len(LONG), len(LONGEST_STORED)) == (100, 80)
    steps, answer = films.ask(
        "How many films have the long title?",
        [("submit", {"sql": QUERY.format(LONG)}), "1 film has it."],
    )
    assert steps[1].result == "Accepted."
    assert answer.queries[0].rows == [[1]]


def test_an_investigation_gets_no_warning_about_a_long_value(films):
    claim = {"text": "1 film has the long title.", "query": "q1"}
    done = {"answer": "1", "conclusion": "There is 1 film.", "claims": [claim]}
    steps, _ = films.ask(
        "How many films have the long title?",
        [("run_query", {"sql": QUERY.format(LONG)}), ("finish", done)],
        mode="investigation",
    )
    assert steps[1].result.startswith("Result q1, 1 row:")
    assert "No row has" not in steps[1].result


def test_the_longest_stored_value_is_still_found(films):
    steps, _ = films.ask(
        "How many films have that title?",
        [
            ("find_values", {"text": LONGEST_STORED}),
            ("submit", {"sql": QUERY.format(LONGEST_STORED)}),
            "1 film has it.",
        ],
    )
    assert steps[1].result == f"Closest stored values:\nfilms.title = '{LONGEST_STORED}'"
    assert steps[2].result == "Accepted."


def test_a_misspelled_value_that_could_be_stored_still_gets_the_warning(films):
    misspelled = LONGEST_STORED.replace("Strange", "Strangr")
    submit = ("submit", {"sql": QUERY.format(misspelled)})
    steps, _ = films.ask("How many films have it?", [submit, submit, "0 films have it."])
    assert f"No row has films.title = '{misspelled}'." in steps[1].result
    assert f"Closest stored values: '{LONGEST_STORED}'" in steps[1].result


def test_a_search_for_a_long_value_points_to_a_query(films):
    steps, _ = films.ask(
        "Is there a film with the long title?",
        [("find_values", {"text": LONG}), ("decline", {"reason": "Only a test."})],
    )
    assert steps[1].result == "That column does not exist or is not indexed. Use run_query."
