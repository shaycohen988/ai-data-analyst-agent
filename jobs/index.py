"""Builds index.db: table descriptions, foreign-key links, definitions and stored values."""

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from jobs.describe import known
from jobs.facts import Column, literal, quoted, read_notes, read_table, shorten
from services.retrieval.text import normalize, words

MAX_DISTINCT = 20_000  # A column with more values holds free text or ids, not categories.
MAX_VALUE_LENGTH = 80

SCHEMA = """
CREATE TABLE tables (id INTEGER PRIMARY KEY, name TEXT UNIQUE, schema_text TEXT);
CREATE VIRTUAL TABLE tables_fts USING fts5(body, tokenize = 'porter unicode61');
CREATE TABLE links (source TEXT, target TEXT, PRIMARY KEY (source, target));
CREATE TABLE definitions (id INTEGER PRIMARY KEY, text TEXT);
CREATE VIRTUAL TABLE definitions_fts USING fts5(body, tokenize = 'porter unicode61');
CREATE TABLE value_columns (id INTEGER PRIMARY KEY, table_name TEXT, column_name TEXT);
CREATE TABLE stored_values (id INTEGER PRIMARY KEY, column_id INTEGER, value TEXT, plain TEXT);
CREATE VIRTUAL TABLE values_fts USING fts5(
    plain, content = '', detail = none, tokenize = 'trigram'
);
CREATE TABLE built_from (part TEXT PRIMARY KEY, id TEXT);
"""


def build_index(
    warehouse: Path,
    sources: list[Path],
    descriptions: Path,
    definitions: Path,
    texts: dict[str, Any],
    target: Path,
    built_from: dict[str, str],
) -> None:
    """`texts` holds the descriptions that the model wrote. What people wrote comes first."""
    partial = target.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    data = sqlite3.connect(f"{warehouse.resolve().as_uri()}?mode=ro", uri=True)
    data.text_factory = lambda raw: raw.decode("utf-8", "replace")
    db = sqlite3.connect(partial)
    try:
        db.execute("PRAGMA journal_mode = OFF")
        db.execute("PRAGMA synchronous = OFF")
        db.executescript(SCHEMA)
        for source in sources:
            for table in table_names(source):
                _add_table(db, data, source.stem, table, _explain(descriptions, texts, table))
        _add_links(db, data)
        names = {source.stem for source in sources}
        notes = json.loads(definitions.read_text("utf-8")) if definitions.exists() else []
        for item in notes:
            if item["source"] in names:
                row = db.execute("INSERT INTO definitions (text) VALUES (?)", (item["text"],))
                db.execute(
                    "INSERT INTO definitions_fts (rowid, body) VALUES (?, ?)",
                    (row.lastrowid, words(item["text"])),
                )
        db.execute("CREATE INDEX stored_values_plain ON stored_values (plain)")
        db.execute("CREATE INDEX stored_values_column ON stored_values (column_id)")
        db.execute("INSERT INTO values_fts (rowid, plain) SELECT id, plain FROM stored_values")
        db.executemany("INSERT INTO built_from VALUES (?, ?)", built_from.items())
        db.commit()
    finally:
        db.close()
        data.close()
    partial.replace(target)


def table_names(source: Path) -> list[str]:
    db = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return [
            name
            for (name,) in db.execute(
                """SELECT name FROM sqlite_master
                   WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                     AND name IN (SELECT name FROM pragma_table_list
                                  WHERE schema = 'main' AND type = 'table')
                   ORDER BY rowid"""
            )
        ]
    finally:
        db.close()


def _explain(descriptions: Path, texts: dict[str, Any], table: str) -> tuple[str, dict[str, str]]:
    """What the table means, and what each column means by lower-case name."""
    written = texts.get(table, {})
    columns = {
        name.strip().lower(): known(text.get("meaning", ""))
        for name, text in written.get("columns", {}).items()
    }
    return known(written.get("description", "")), columns | read_notes(descriptions, table)


def _add_table(db, data, source: str, name: str, explained: tuple[str, dict[str, str]]) -> None:
    about, notes = explained
    table = read_table(data, name)
    lines = []
    for column in table.columns:
        values = _index_values(db, data, name, column)
        comment = [shorten(notes.get(column.name.strip().lower(), "")).rstrip(".")]
        if values and len(values) <= 8:
            comment.append(f"values: {', '.join(map(literal, values))}")
        elif column.examples:
            comment.append(f"examples: {', '.join(map(literal, column.examples))}")
        text = "; ".join(part for part in [*comment, *column.facts()] if part)
        lines.append((f"  {quote(column.name)} {column.kind}".rstrip(), text))
    if table.primary_key:
        lines.append((f"  PRIMARY KEY ({', '.join(map(quote, table.primary_key))})", ""))
    for key in table.foreign_keys:
        target = f"{quote(key[2])} ({quote(key[4])})" if key[4] else quote(key[2])
        lines.append((f"  FOREIGN KEY ({quote(key[3])}) REFERENCES {target}", ""))
    body = "\n".join(
        line + ("," if i < len(lines) - 1 else "") + (f" -- {note}" if note else "")
        for i, (line, note) in enumerate(lines)
    )
    header = f"{table.rows} rows" + (f". {about}" if about else "")
    text = f"CREATE TABLE {quote(name)} ( -- {header}\n{body}\n);"
    row = db.execute("INSERT INTO tables (name, schema_text) VALUES (?, ?)", (name, text))
    search_body = " ".join(words(part) for part in [source, name, *(c.name for c in table.columns)])
    db.execute("INSERT INTO tables_fts (rowid, body) VALUES (?, ?)", (row.lastrowid, search_body))


def _index_values(db, data, table: str, column: Column) -> list[str]:
    """Stores the distinct values of a text column. Returns them, or [] if not indexed."""
    if not re.search("char|text|clob", column.kind.lower()):
        return []
    name = quoted(column.name)
    values = [
        value
        for (value,) in data.execute(
            f"SELECT DISTINCT {name} FROM {quoted(table)} LIMIT {MAX_DISTINCT + 1}"
        )
    ]
    if len(values) > MAX_DISTINCT:
        return []
    values = [v for v in values if isinstance(v, str) and 0 < len(v) <= MAX_VALUE_LENGTH]
    if not values:
        return []
    row = db.execute(
        "INSERT INTO value_columns (table_name, column_name) VALUES (?, ?)", (table, column.name)
    )
    db.executemany(
        "INSERT INTO stored_values (column_id, value, plain) VALUES (?, ?, ?)",
        ((row.lastrowid, value, normalize(value)) for value in values),
    )
    return values


def _add_links(db, data) -> None:
    names = {name.lower(): name for (name,) in db.execute("SELECT name FROM tables")}
    for name in names.values():
        for key in data.execute(f"PRAGMA foreign_key_list({quoted(name)})"):
            target = names.get(key[2].lower())
            if target and target != name:
                db.executemany(
                    "INSERT OR IGNORE INTO links VALUES (?, ?)", [(name, target), (target, name)]
                )


def quote(name: str) -> str:
    """Quotes a name only if SQLite needs it, because plain names are easier for a small model."""
    if re.fullmatch(r"[A-Za-z_]\w*", name):
        try:
            _scratch.execute(f"EXPLAIN CREATE TABLE {name} ({name})")
            return name
        except sqlite3.OperationalError:
            pass
    return '"' + name.replace('"', '""') + '"'


_scratch = sqlite3.connect(":memory:")
