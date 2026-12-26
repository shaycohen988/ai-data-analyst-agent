"""What the build module stores, the search must find. No prepare job and no warehouse is needed."""

from itertools import count

import pytest

from services.retrieval.build import built_from, new_index
from services.retrieval.index import Index


@pytest.fixture
def path(tmp_path):
    return tmp_path / "index.db"


def test_what_is_stored_is_found_again(path, embedder):
    with new_index(path, embedder, {}) as index:
        index.add_values("doctors", "name", ["Zoë Smith", "Ali Khan"])
        index.add_table(
            source="clinic",
            name="doctors",
            schema_text="CREATE TABLE doctors (doctor_id, name);",
            description="One row per person who treats patients.",
            other_words=["surgeons"],
            columns={"doctor_id": [], "name": ["What they are called", "surname"]},
            links=[],
        )
        index.add_table(
            source="clinic",
            name="Visits",
            schema_text="CREATE TABLE Visits (doctor_id, fee);",
            description="",
            other_words=[],
            columns={"doctor_id": [], "fee": []},
            links=["Doctors", "Visits", "rooms"],  # SQLite ignores case. There are no rooms.
        )
        index.add_definition("income refers to SUM(fee)")
        index.add_definition("busy doctor refers to more than 20 visits")

    found = Index(path, embedder, small=0)
    for question in ("treats", "surgeons", "surname", "physician"):
        tables = found.search(question, tables=1).tables
        assert [(table.name, table.linked) for table in tables] == [
            ("doctors", False),
            ("Visits", True),
        ]
    assert tables[0].schema_text == "CREATE TABLE doctors (doctor_id, name);"
    assert [table.name for table in found.search("fee", tables=1).tables] == ["Visits", "doctors"]
    assert found.search("total income").definitions[0].text == "income refers to SUM(fee)"
    match = found.values("zoe smith", "doctors", "name").matches[0]
    assert (match.table, match.column, match.value) == ("doctors", "name", "Zoë Smith")


def test_a_build_that_fails_leaves_the_previous_index(path, embedder):
    with new_index(path, embedder, {"data": "first"}) as index:
        index.add_definition("income refers to SUM(fee)")
    with pytest.raises(ZeroDivisionError), new_index(path, embedder, {"data": "second"}) as index:
        index.add_definition("profit refers to income minus costs")
        raise ZeroDivisionError
    assert built_from(path)["data"] == "first"
    found = Index(path, embedder).search("income").definitions
    assert [note.text for note in found] == ["income refers to SUM(fee)"]


@pytest.mark.parametrize(
    ("values", "all_stored"),
    [
        (["red", "x" * 80], True),
        (["red", "x" * 81], False),
        (["red", "", None], True),  # Nothing worth finding is missing.
        (["red", b"\x00"], False),
        ([], True),
    ],
)
def test_the_job_learns_whether_all_values_were_stored(path, embedder, values, all_stored):
    with new_index(path, embedder, {}) as index:
        assert index.add_values("paint", "colour", values) is all_stored
    found = Index(path, embedder).values("red", "paint", "colour")
    assert [match.value for match in found.matches] == values[:1]
    assert found.indexed == bool(values)


def test_a_column_with_too_many_values_is_left_out(path, embedder):
    with new_index(path, embedder, {}) as index:
        assert index.add_values("paint", "code", map(str, range(20_000)))
        assert not index.add_values("paint", "serial", map(str, count()))  # It stops reading.
    found = Index(path, embedder)
    assert found.values("19999", "paint", "code").exact
    assert not found.values("1", "paint", "serial").indexed
