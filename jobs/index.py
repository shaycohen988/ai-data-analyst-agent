"""Builds index.db: table descriptions, foreign-key links, definitions and stored values."""

import csv
import json
import re
import sqlite3
from pathlib import Path

from services.retrieval.text import normalize, words

MAX_DISTINCT = 20_000  # A column with more values holds free text or ids, not categories.
MAX_VALUE_LENGTH = 80
MAX_NOTE_LENGTH = 240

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
CREATE TABLE built_from (part TEXT PRIMARY KEY, fingerprint TEXT);
"""


def build_index(
    warehouse: Path,
    sources: list[Path],
    descriptions: Path,
    definitions: Path,
    target: Path,
    built_from: dict[str, str],
) -> None:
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
                notes = _read_notes(descriptions / source.stem / f"{table}.csv")
                _add_table(db, data, source.stem, table, notes)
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


def _read_notes(path: Path) -> dict[str, str]:
    """Column descriptions, from a CSV file in the format that BIRD uses."""
    if not path.exists():
        return {}
    notes = {}
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as file:
        for row in csv.DictReader(file):
            parts = [row.get("column_description"), row.get("value_description")]
            text = ". ".join(" ".join(part.split()) for part in parts if part and part.strip())
            if len(text) > MAX_NOTE_LENGTH:
                text = text[:MAX_NOTE_LENGTH].rsplit(" ", 1)[0] + " …"
            notes[row["original_column_name"].strip().lower()] = text
    return notes


def _add_table(db, data, source: str, table: str, notes: dict[str, str]) -> None:
    # Unlike table_info, this includes generated columns.
    columns = data.execute(f'PRAGMA table_xinfo("{table}")').fetchall()
    rows = data.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
    lines = []
    for _, column, kind, *_ in columns:
        values = _index_values(db, data, table, column, kind)
        examples = values if values and len(values) <= 8 else _examples(data, table, column)
        label = "values" if values and len(values) <= 8 else "examples"
        comment = [notes.get(column.strip().lower(), "")]
        if examples:
            comment.append(f"{label}: {', '.join(_literal(value) for value in examples)}")
        text = "; ".join(part for part in comment if part)
        lines.append((f"  {quote(column)} {kind}".rstrip(), text))
    keys = [column[1] for column in sorted(columns, key=lambda c: c[5]) if column[5]]
    if keys:
        lines.append((f"  PRIMARY KEY ({', '.join(map(quote, keys))})", ""))
    for key in data.execute(f'PRAGMA foreign_key_list("{table}")').fetchall():
        target = f"{quote(key[2])} ({quote(key[4])})" if key[4] else quote(key[2])
        lines.append((f"  FOREIGN KEY ({quote(key[3])}) REFERENCES {target}", ""))
    body = "\n".join(
        line + ("," if i < len(lines) - 1 else "") + (f" -- {note}" if note else "")
        for i, (line, note) in enumerate(lines)
    )
    text = f"CREATE TABLE {quote(table)} ( -- {rows} rows\n{body}\n);"
    row = db.execute("INSERT INTO tables (name, schema_text) VALUES (?, ?)", (table, text))
    search_body = " ".join(words(name) for name in [source, table, *(c[1] for c in columns)])
    db.execute("INSERT INTO tables_fts (rowid, body) VALUES (?, ?)", (row.lastrowid, search_body))


def _index_values(db, data, table: str, column: str, kind: str) -> list[str]:
    """Stores the distinct values of a text column. Returns them, or [] if not indexed."""
    if not re.search("char|text|clob", kind.lower()):
        return []
    values = [
        value
        for (value,) in data.execute(
            f'SELECT DISTINCT "{column}" FROM "{table}" LIMIT {MAX_DISTINCT + 1}'
        )
    ]
    if len(values) > MAX_DISTINCT:
        return []
    values = [v for v in values if isinstance(v, str) and 0 < len(v) <= MAX_VALUE_LENGTH]
    if not values:
        return []
    row = db.execute(
        "INSERT INTO value_columns (table_name, column_name) VALUES (?, ?)", (table, column)
    )
    db.executemany(
        "INSERT INTO stored_values (column_id, value, plain) VALUES (?, ?, ?)",
        ((row.lastrowid, value, normalize(value)) for value in values),
    )
    return values


def _examples(data, table: str, column: str) -> list:
    return [
        value
        for (value,) in data.execute(
            f'SELECT DISTINCT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL LIMIT 2'
        )
    ]


def _literal(value) -> str:
    if isinstance(value, str):
        short = value if len(value) <= 40 else value[:40] + "…"
        return "'" + " ".join(short.split()).replace("'", "''") + "'"
    return str(value)


def _add_links(db, data) -> None:
    names = {name.lower(): name for (name,) in db.execute("SELECT name FROM tables")}
    for name in names.values():
        for key in data.execute(f'PRAGMA foreign_key_list("{name}")'):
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
