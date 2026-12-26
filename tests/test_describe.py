"""The model explains what nobody else has explained. Its text must never replace a person's."""

import json
import sqlite3

import httpx2
import pytest
from starlette.testclient import TestClient

from jobs.describe import SYSTEM, Model, _series, describe, known, read_texts
from jobs.facts import Column, read_table
from sample import shop
from tests.fake_model.server import create_app

CLINIC = """
CREATE TABLE doctors (doctor_id INTEGER PRIMARY KEY, name TEXT, started TEXT, fee REAL);
INSERT INTO doctors VALUES (1, 'Zoë Smith', '2001-05-01', 50), (2, 'Ali Khan', NULL, 80);
"""


def scripted(body: dict):
    """Explains whatever it is asked about."""
    properties = body["tools"][0]["function"]["parameters"]
    if "description" in properties["properties"]:
        return "write", {"description": "One doctor per row.", "other_words": ["physician"]}
    names = properties["$defs"]["ColumnText"]["properties"]["name"]["enum"]
    texts = [{"name": n, "meaning": f"The {n}.", "other_words": [n.upper()]} for n in names]
    return "write", {"columns": texts}


@pytest.fixture
def clinic(tmp_path):
    db = sqlite3.connect(tmp_path / "warehouse.db")
    db.executescript(CLINIC)
    db.close()
    return tmp_path


def run(folder, reply=scripted) -> tuple[dict, list[dict]]:
    """The texts, and what the model was asked."""
    requests = []

    def record(body: dict):
        requests.append(body)
        return reply(body)

    http = TestClient(create_app(record), base_url="http://testserver/v1")
    file = folder / "generated" / "descriptions.json"
    texts = describe(folder / "warehouse.db", folder / "descriptions", file, Model(http))
    return texts, requests


def test_every_table_and_column_is_explained_and_saved(clinic):
    texts, _ = run(clinic)
    assert texts["doctors"]["description"] == "One doctor per row."
    assert texts["doctors"]["columns"]["fee"] == {"meaning": "The fee.", "other_words": ["FEE"]}
    assert list(texts["doctors"]["columns"]) == ["doctor_id", "name", "started", "fee"]
    assert read_texts(clinic / "generated" / "descriptions.json") == texts


def test_the_model_sees_facts_and_examples(clinic):
    _, requests = run(clinic)
    system, user = (message["content"] for message in requests[0]["messages"])
    assert system == SYSTEM
    assert "- fee REAL; examples 50.0, 80.0; range 50.0 to 80.0" in user
    assert "started TEXT; examples '2001-05-01'; 1 missing" in user


def test_the_model_can_only_name_real_columns_and_a_few_words(clinic):
    _, requests = run(clinic)
    columns = requests[1]["tools"][0]["function"]["parameters"]
    column = columns["$defs"]["ColumnText"]["properties"]
    assert column["name"]["enum"] == ["doctor_id", "name", "started", "fee"]
    assert column["other_words"]["maxItems"] == 4
    assert columns["properties"]["columns"]["minItems"] == 4


def test_nothing_is_asked_twice(clinic):
    run(clinic)
    assert run(clinic)[1] == []


def test_a_column_with_spaces_around_its_name_is_described_once(tmp_path):
    db = sqlite3.connect(tmp_path / "warehouse.db")
    db.execute('CREATE TABLE shops (id INTEGER PRIMARY KEY, " city " TEXT)')
    db.close()
    texts, _ = run(tmp_path)
    assert list(texts["shops"]["columns"]) == ["id", " city "]
    assert run(tmp_path)[1] == []


def test_text_from_people_is_kept(clinic):
    folder = clinic / "descriptions" / "clinic"
    folder.mkdir(parents=True)
    (folder / "doctors.csv").write_text(
        "original_column_name,column_description\nName,full name with title\n", "utf-8"
    )
    file = clinic / "generated" / "descriptions.json"
    file.parent.mkdir()
    mine = {"doctors": {"description": "My own words.", "columns": {"fee": {"meaning": "Euros."}}}}
    file.write_text(json.dumps(mine), "utf-8")
    texts, requests = run(clinic)
    assert texts["doctors"]["description"] == "My own words."
    assert texts["doctors"]["columns"]["fee"] == {"meaning": "Euros."}
    assert set(texts["doctors"]["columns"]) == {"fee", "doctor_id", "started"}
    assert "full name with title" not in requests[0]["messages"][1]["content"]


def test_a_forgotten_column_is_asked_again(clinic):
    def forgetful(body: dict):
        name, arguments = scripted(body)
        if len(arguments.get("columns", [])) > 1:
            arguments["columns"][0] = arguments["columns"][1]
        return name, arguments

    texts, requests = run(clinic, forgetful)
    assert texts["doctors"]["columns"]["doctor_id"]["meaning"] == "The doctor_id."
    assert len(requests) == 3


def test_numbered_columns_are_explained_once(tmp_path):
    db = sqlite3.connect(tmp_path / "warehouse.db")
    players = ", ".join(f"player_{n} INTEGER" for n in range(1, 12))
    db.execute(f"CREATE TABLE matches (B365H REAL, {players}, half1 INTEGER, half2 INTEGER)")
    db.execute("INSERT INTO matches (player_1) VALUES (7)")
    db.commit()
    db.close()

    def numbered(body: dict):
        name, arguments = scripted(body)
        for column in arguments.get("columns", []):
            column["meaning"] = f"About {column['name']}."
        return name, arguments

    texts, requests = run(tmp_path, numbered)
    columns = texts["matches"]["columns"]
    assert columns["player_1"]["meaning"] == "About player_1."
    assert columns["player_11"]["meaning"] == "About player_11."
    assert columns["half2"]["meaning"] == "About half2."  # Two columns are not a series.
    asked = requests[1]["messages"][1]["content"]
    assert "- player_# INTEGER; examples 7; # stands for a number, 11 columns" in asked
    assert "player_2" not in asked
    assert len(columns) == 14


def test_numbers_make_a_series_only_if_the_name_means_something():
    def series(*columns: tuple[str, str]) -> dict[str, list[str]]:
        return _series([Column(name, kind) for name, kind in columns])

    alike = [(f"home_player_X{n}", "INTEGER") for n in range(3)]
    assert series(*alike) == {"home_player_X#": [name for name, _ in alike]}
    assert series(("A1", "TEXT"), ("A2", "TEXT"), ("A3", "TEXT")).keys() == {"A1", "A2", "A3"}
    # Different types mean different things, whatever the names say.
    mixed = series(("col1", "TEXT"), ("col2", "REAL"), ("col3", "INTEGER"))
    assert mixed.keys() == {"col1", "col2", "col3"}


def test_useless_replies_are_marked_and_not_repeated(clinic):
    texts, _ = run(clinic, lambda _: "I would rather chat.")
    assert texts["doctors"]["description"] == "unknown"
    assert {text["meaning"] for text in texts["doctors"]["columns"].values()} == {"unknown"}
    assert run(clinic)[1] == []


def test_without_a_model_the_job_goes_on(clinic, capsys):
    http = httpx2.Client(base_url="http://127.0.0.1:9", timeout=5)
    file = clinic / "generated" / "descriptions.json"
    texts = describe(clinic / "warehouse.db", clinic / "descriptions", file, Model(http))
    assert not texts.get("doctors", {}).get("description")
    assert "The next start tries again" in capsys.readouterr().out
    assert run(clinic)[0]["doctors"]["description"] == "One doctor per row."


def test_the_sample_shop_needs_no_model(built, capsys):
    before = shop.TEXTS.read_bytes()
    refuse = Model(httpx2.Client(base_url="http://127.0.0.1:9", timeout=5))
    texts = describe(built / "warehouse.db", shop.DESCRIPTIONS, shop.TEXTS, refuse)
    assert set(texts) == {"customers", "products", "orders", "order_items", "returns"}
    assert all(known(text["description"]) for text in texts.values())
    assert shop.TEXTS.read_bytes() == before
    assert "Describing" not in capsys.readouterr().out


def test_a_damaged_file_is_reported_and_not_replaced(clinic):
    file = clinic / "generated" / "descriptions.json"
    file.parent.mkdir()
    file.write_text('{"doctors": ', "utf-8")
    with pytest.raises(SystemExit, match="not valid JSON"):
        run(clinic)
    assert file.read_text("utf-8") == '{"doctors": '


def test_facts_leave_out_ranges_that_mean_nothing(tmp_path):
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE "odd ""name" (id INTEGER PRIMARY KEY, shopId INTEGER, year TEXT, city TEXT,
                                   same INTEGER, "a ""b" REAL);
        INSERT INTO "odd ""name" VALUES (1, 7, '1935', 'Rome', 3, 1.5);
        INSERT INTO "odd ""name" VALUES (2, 9, '2013', 'Bonn', 3, 2);
    """)
    table = read_table(db, 'odd "name')
    assert {column.name: column.span for column in table.columns if column.span} == {
        "year": ("1935", "2013"),
        'a "b': (1.5, 2.0),
    }


def test_a_table_with_very_many_columns(tmp_path):
    db = sqlite3.connect(":memory:")
    db.execute(f"CREATE TABLE wide ({', '.join(f'c{n} INTEGER' for n in range(1200))})")
    db.execute("INSERT INTO wide (c0, c1199) VALUES (1, 5)")
    columns = read_table(db, "wide").columns
    assert (columns[1].missing, columns[1199].missing, columns[1199].examples) == (1, 0, [5])
