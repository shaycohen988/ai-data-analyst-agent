from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest

from contracts.retrieval import ValueMatch
from services.retrieval import model_files
from services.retrieval.embed import BgeSmall
from services.retrieval.index import Index


@pytest.fixture
def choosy(built, embedder) -> Index:
    """Chooses tables although the shop has only five."""
    return Index(built / "index.db", embedder, small=0)


def test_a_small_database_is_shown_in_full(index):
    for question in ("Who is Batman?", "Which product category sells best?"):
        tables = index.search(question, tables=1).tables
        assert len(tables) == 5
        assert not any(table.linked for table in tables)
    assert index.search("customers", tables=0).tables == []


def test_every_answer_lists_the_names_of_all_tables(choosy):
    found = choosy.search("customers", tables=1)
    assert found.all_tables == ["customers", "order_items", "orders", "products", "returns"]


def test_finds_tables_and_follows_foreign_keys(choosy):
    found = choosy.search("Which product category sells best?", tables=1)
    assert [(t.name, t.linked) for t in found.tables] == [
        ("products", False),
        ("order_items", True),
    ]


def test_schema_text_explains_codes(index):
    customers = next(t for t in index.search("customers").tables if t.name == "customers")
    assert "A is active, P is paused, C is closed" in customers.schema_text
    assert "FOREIGN KEY (customer_id)" not in customers.schema_text


def test_finds_the_business_definition(index):
    found = index.search("How many active customers are there?")
    assert found.definitions[0].text == "active customer refers to customers.status = 'A'"


def test_definitions_are_found_by_meaning_too(index):
    active = "active customer refers to customers.status = 'A'"  # Only vectors know "patrons".
    assert index.search("patrons", by="words").definitions == []
    assert index.search("patrons", definitions=1).definitions[0].text == active

    def found(by: str, count: int) -> list[str]:
        question = "patrons with a late delivery, cancelled order or return rate"
        notes = index.search(question, definitions=count, by=by).definitions
        return [note.text for note in notes]

    assert active not in found("words", 5)
    assert found("both", 3)[:2] == found("words", 2)
    assert found("both", 3)[2] in found("meaning", 3)
    assert len(set(found("both", 5))) == 5
    assert index.search("patrons", definitions=0).definitions == []


def test_each_way_of_searching_has_its_own_places(choosy):
    question = "patrons with an order"  # Only the vectors know the word "patrons".

    def found(by: str, count: int) -> list[str]:
        tables = choosy.search(question, tables=count, by=by).tables
        return [table.name for table in tables if not table.linked]

    assert "customers" not in found("words", 2)
    assert found("meaning", 1) == ["customers"]
    assert found("both", 2) == [found("words", 1)[0], "customers"]
    # Words alone would fill three places. One of them belongs to the meaning.
    assert len(found("words", 3)) == 3
    assert found("both", 3)[:2] == found("words", 2)
    assert found("both", 3)[2] == "customers"


@pytest.mark.parametrize("question", ["what is the", "patrons", "?"])
def test_meaning_fills_the_places_that_words_leave_empty(choosy, question):
    assert choosy.search(question, tables=2, by="words").tables == []
    found = choosy.search(question, tables=2).tables
    assert len([table for table in found if not table.linked]) == 2


def test_descriptions_can_be_searched_but_guessed_words_are_not_shown(choosy):
    found = choosy.search("complaints", tables=1, by="words").tables  # One of its `other_words`.
    assert found[0].name == "returns"
    assert "One row per order that a customer sent back" in found[0].schema_text
    assert "complaints" not in found[0].schema_text


def test_an_index_from_another_embedding_model_is_refused(built, embedder):
    embedder.name = "newer"
    with pytest.raises(ValueError, match="built with fake, not with newer"):
        Index(built / "index.db", embedder)


def test_downloaded_model_files_are_checked(tmp_path, monkeypatch):
    (tmp_path / "server").mkdir()
    (tmp_path / "server" / "model").write_bytes(b"weights")
    monkeypatch.setattr(model_files, "ADDRESS", (tmp_path / "server").as_uri())
    monkeypatch.setattr(model_files, "FILES", {"model": sha256(b"weights").hexdigest()})
    model_files.fetch(tmp_path / "models")
    assert (tmp_path / "models" / "model").read_bytes() == b"weights"
    monkeypatch.setattr(model_files, "FILES", {"model": sha256(b"other").hexdigest()})
    with pytest.raises(ValueError, match="not the expected file"):
        model_files.fetch(tmp_path / "elsewhere")
    assert not (tmp_path / "elsewhere" / "model").exists()


FOLDER = Path(__file__).parent.parent / "data" / "models" / model_files.NAME


@pytest.mark.skipif(not FOLDER.exists(), reason="needs the downloaded embedding model")
def test_the_real_model_puts_close_meanings_together():
    model = BgeSmall(FOLDER)
    texts = ["income: money that members paid", "the weather in Oslo " * 200, "cars"]
    vectors = model.passages(texts)
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-4)
    assert np.argmax(vectors @ model.question("When did Connor pay his dues?")) == 0
    # The batch and the order must not change a result.
    assert np.allclose(vectors[2], model.passages(["cars"])[0], atol=0.02)


def test_value_lookup_forgives_spelling(index):
    munich = ValueMatch(table="customers", column="city", value="München")
    for text in ("Munich", "munchen", "MÜNCHEN"):
        found = index.values(text, "customers", "city")
        assert found.matches[0] == munich
        assert not found.exact
    assert index.values("München", "customers", "city").exact


def test_value_lookup_lists_a_short_column_when_nothing_is_similar(index):
    found = index.values("delivered", "orders", "status")
    assert {match.value for match in found.matches} == {"D", "S", "X"}


def test_unknown_column_is_reported(index):
    assert not index.values("x", "orders", "delivery_days").indexed
