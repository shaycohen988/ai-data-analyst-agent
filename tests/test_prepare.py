"""The prepare job must accept SQLite files that it has never seen, and notice when they change."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from jobs import prepare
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
def run(tmp_path, monkeypatch, embedder):
    """Prepares whatever is in the input folder, and opens the result as the services do."""
    (tmp_path / "input" / "sources").mkdir(parents=True)

    def run() -> tuple[Warehouse, Index]:
        warehouse, index = tmp_path / "warehouse.db", tmp_path / "index.db"
        options = [f"--input={tmp_path / 'input'}", f"--warehouse={warehouse}", f"--index={index}"]
        options += [f"--texts={tmp_path / 'descriptions.json'}", "--no-model"]
        monkeypatch.setattr(sys, "argv", ["prepare", "clinic", *options])
        prepare.main()
        return Warehouse(warehouse), Index(index, embedder, small=0)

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


def test_the_schema_lists_the_values_only_if_there_are_no_others(run, tmp_path):
    long = "x" * 81  # Too long to be stored.
    rows = [(f"e{n}", f"n{n}", "matt", "new") for n in range(8)]
    rows += [("", "n8", "", long), (None, None, None, None)]
    file = tmp_path / "input" / "sources" / "shop.db"
    create(file, "CREATE TABLE paint (eight TEXT, nine TEXT, finish TEXT, note TEXT)")
    db = sqlite3.connect(file)
    with db:
        db.executemany("INSERT INTO paint VALUES (?, ?, ?, ?)", rows)
    db.close()
    lines = run()[1].search("paint").tables[0].schema_text.splitlines()
    assert lines[1:5] == [
        "  eight TEXT, -- values: 'e0', 'e1', 'e2', 'e3', 'e4', 'e5', 'e6', 'e7'; 1 missing",
        "  nine TEXT, -- examples: 'n0', 'n1'; 1 missing",
        "  finish TEXT, -- values: 'matt'; 1 missing",
        f"  note TEXT -- examples: 'new', '{long[:40]}…'; 1 missing",
    ]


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


@pytest.fixture
def clinic(run, tmp_path):
    """A prepared dataset, and a way to see which of its two files were written again."""
    create(tmp_path / "input" / "sources" / "clinic.db", CLINIC)
    run()

    def rebuilt() -> set[str]:
        names = ("warehouse.db", "index.db")
        for name in names:
            os.utime(tmp_path / name, ns=(0, 0))
        run()
        return {name for name in names if (tmp_path / name).stat().st_mtime_ns}

    return rebuilt


def test_nothing_is_done_twice(clinic, capsys):
    assert clinic() == set()
    assert "Nothing has changed" in capsys.readouterr().out


def test_changed_data_is_noticed(clinic, run, tmp_path):
    create(
        tmp_path / "input" / "sources" / "clinic.db", "INSERT INTO doctors VALUES (3, 'Mia Lee')"
    )
    assert clinic() == {"warehouse.db", "index.db"}
    warehouse, index = run()
    assert warehouse.run("SELECT count(*) FROM doctors").rows == [[3]]
    assert index.values("mia lee").exact is False
    assert index.values("mia lee").matches[0].value == "Mia Lee"


def test_a_new_file_and_a_removed_file_are_noticed(clinic, run, tmp_path):
    pharmacy = tmp_path / "input" / "sources" / "pharmacy.db"
    create(pharmacy, "CREATE TABLE drugs (name TEXT)")
    assert clinic() == {"warehouse.db", "index.db"}
    assert "drugs" in run()[0].schema
    pharmacy.unlink()
    assert clinic() == {"warehouse.db", "index.db"}
    assert "drugs" not in run()[0].schema


def test_changed_text_rebuilds_only_the_index(clinic, run, tmp_path):
    (tmp_path / "input" / "definitions.json").write_text(
        json.dumps([{"source": "clinic", "text": "income refers to SUM(fee)"}])
    )
    assert clinic() == {"index.db"}
    folder = tmp_path / "input" / "descriptions" / "clinic"
    folder.mkdir(parents=True)
    for text in ("full name", "family name"):  # The same file, new and then changed.
        (folder / "doctors.csv").write_text(
            f"original_column_name,column_description\nname,{text}\n"
        )
        assert clinic() == {"index.db"}
        assert text in run()[1].search("doctors").tables[0].schema_text


def test_text_from_the_model_is_used_until_a_person_writes_something(clinic, run, tmp_path):
    column = {"meaning": "What the doctor is called.", "other_words": []}
    unknown = {"meaning": "Unknown.", "other_words": []}
    texts = {
        "description": "One doctor per row.",
        "columns": {"name": column, "doctor_id": unknown},
    }
    (tmp_path / "descriptions.json").write_text(json.dumps({"doctors": texts}))
    assert clinic() == {"index.db"}
    schema = run()[1].search("doctors").tables[0].schema_text
    assert "CREATE TABLE doctors ( -- 2 rows. One doctor per row." in schema
    assert "probably: What the doctor is called" in schema
    assert "nknown" not in schema

    texts["checked"] = True
    (tmp_path / "descriptions.json").write_text(json.dumps({"doctors": texts}))
    schema = run()[1].search("doctors").tables[0].schema_text
    assert "What the doctor is called" in schema
    assert "probably" not in schema

    folder = tmp_path / "input" / "descriptions" / "clinic"
    folder.mkdir(parents=True)
    (folder / "doctors.csv").write_text("original_column_name,column_description\nname,full name\n")
    schema = run()[1].search("doctors").tables[0].schema_text
    assert "full name" in schema
    assert "What the doctor is called" not in schema


def test_changed_code_rebuilds(clinic, monkeypatch, tmp_path):
    code = tmp_path / "index.py"
    code.write_text("# a newer version")
    monkeypatch.setattr(prepare, "INDEX_CODE", [code])
    assert clinic() == {"index.db"}
    monkeypatch.setattr(prepare, "WAREHOUSE_CODE", [code])
    assert clinic() == {"warehouse.db", "index.db"}


def test_all_code_that_builds_is_watched_for_changes():
    """None of that code is in `contracts`, which the image of the job does not hold."""
    code = """
import sys, jobs.prepare
for name, module in sys.modules.items():
    if name.split(".")[0] in ("jobs", "services", "contracts"):
        print(module.__file__)
"""
    run = [sys.executable, "-c", code]
    printed = subprocess.run(run, cwd=prepare.ROOT, capture_output=True, text=True, check=True)
    files = {Path(line) for line in printed.stdout.splitlines()}
    files = {file for file in files if file.stat().st_size}  # Without the empty __init__.py.
    watched = {*prepare.WAREHOUSE_CODE, *prepare.INDEX_CODE}
    assert files - {Path(prepare.__file__)} == watched


@pytest.mark.parametrize("content", [b"", b"not a database"])
def test_an_index_that_cannot_be_read_is_rebuilt(clinic, tmp_path, content):
    (tmp_path / "index.db").write_bytes(content)
    assert clinic() == {"warehouse.db", "index.db"}


def test_a_missing_warehouse_is_rebuilt(clinic, run, tmp_path):
    (tmp_path / "warehouse.db").unlink()
    warehouse, _ = run()
    assert "doctors" in warehouse.schema


def test_a_run_that_stopped_halfway_is_repeated(clinic, run, tmp_path, monkeypatch):
    create(
        tmp_path / "input" / "sources" / "clinic.db", "INSERT INTO doctors VALUES (3, 'Mia Lee')"
    )
    with monkeypatch.context() as broken:
        broken.setattr(prepare, "build_index", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            run()
    assert clinic() == {"warehouse.db", "index.db"}
