"""The build job must accept SQLite files that it has never seen."""

import json
import shutil
import sqlite3
import sys

import pytest

from jobs import build
from services.retrieval.index import Index
from services.sql.warehouse import Warehouse

CLINIC = """
CREATE TABLE doctors (doctor_id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE "patient visits" (
    visit_id INTEGER PRIMARY KEY,
    doctor_id INTEGER REFERENCES doctors (doctor_id),
    "group" TEXT,
    fee REAL,
    fee_with_tax REAL GENERATED ALWAYS AS (fee * 1.2)
);
CREATE INDEX by_doctor ON "patient visits" (doctor_id);
CREATE VIEW expensive AS SELECT * FROM "patient visits" WHERE fee > 100;
CREATE VIRTUAL TABLE doctors_text USING fts5(name);
INSERT INTO doctors VALUES (1, 'Zoë Smith'), (2, 'Ali Khan');
INSERT INTO "patient visits" (doctor_id, "group", fee) VALUES (1, 'child', 50), (2, 'adult', 200);
"""


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Builds whatever is in the input folder, and opens the result as the services do."""
    (tmp_path / "input" / "sources").mkdir(parents=True)

    def run() -> tuple[Warehouse, Index]:
        warehouse, index = tmp_path / "warehouse.db", tmp_path / "index.db"
        options = [f"--input={tmp_path / 'input'}", f"--warehouse={warehouse}", f"--index={index}"]
        monkeypatch.setattr(sys, "argv", ["build", "clinic", *options])
        build.main()
        return Warehouse(warehouse), Index(index)

    return run


def create(path, script):
    db = sqlite3.connect(path)
    db.executescript(script)
    db.close()


@pytest.mark.parametrize("file", ["clinic.sqlite", "clinic.sqlite3", "clinic.DB"])
def test_a_database_alone_is_enough(run, tmp_path, file):
    create(tmp_path / "input" / "sources" / file, CLINIC)
    warehouse, index = run()
    assert set(warehouse.schema) == {"doctors", "patient visits"}
    assert warehouse.run('SELECT fee_with_tax FROM "patient visits"').rows == [[60], [240]]
    tables = index.search("doctors", tables=1).tables
    assert [table.name for table in tables] == ["doctors", "patient visits"]
    assert "fee_with_tax" in tables[1].schema_text
    assert index.values("zoe smith").matches[0].value == "Zoë Smith"


def test_descriptions_and_definitions_are_used_when_present(run, tmp_path):
    inputs = tmp_path / "input"
    create(inputs / "sources" / "clinic.db", CLINIC)
    (inputs / "descriptions" / "clinic").mkdir(parents=True)
    (inputs / "descriptions" / "clinic" / "doctors.csv").write_text(
        "original_column_name,column_description\nname,full name with title\n", "utf-8"
    )
    text = "income refers to SUM(fee)"
    (inputs / "definitions.json").write_text(json.dumps([{"source": "clinic", "text": text}]))
    _, index = run()
    assert "full name with title" in index.search("doctors").tables[0].schema_text
    assert index.search("total income").definitions[0].text == text


def test_wal_database_is_read_in_full_and_left_alone(run, tmp_path):
    db = sqlite3.connect(tmp_path / "clinic.db")
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(CLINIC)
    # While the connection is open, the rows are only in the -wal file.
    files = [tmp_path / "input" / "sources" / name for name in ("clinic.db", "clinic.db-wal")]
    for file in files:
        shutil.copyfile(tmp_path / file.name, file)
    db.close()
    before = [file.read_bytes() for file in files]
    warehouse, _ = run()
    assert [file.read_bytes() for file in files] == before
    assert warehouse.run("SELECT count(*) FROM doctors").rows == [[2]]


def test_two_sources_with_the_same_table_are_refused(run, tmp_path):
    for file in ("north.db", "south.db"):
        create(tmp_path / "input" / "sources" / file, "CREATE TABLE sales (n INTEGER)")
    with pytest.raises(ValueError, match="north.db and south.db both have a table 'sales'"):
        run()


def test_empty_folder_says_where_to_put_the_files(run, capsys):
    with pytest.raises(SystemExit):
        run()
    message = capsys.readouterr().err
    assert ".db, .sqlite, .sqlite3 files in" in message
    assert "sources" in message
