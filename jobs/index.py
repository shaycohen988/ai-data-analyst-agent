"""Gathers the facts about every table, and hands them to the module that builds index.db.

The schema text is written here, because the model that answers reads it.
"""

import json
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain, islice
from pathlib import Path
from typing import Any

from jobs.describe import known
from jobs.facts import (
    Column,
    Table,
    column_key,
    literal,
    quoted,
    read_notes,
    read_table,
    shorten,
)
from services.retrieval.build import IndexBuilder, new_index
from services.retrieval.embed import Embedder

MAX_LISTED = 8  # A column with more values shows two of them as examples.


def build_index(
    warehouse: Path,
    sources: list[Path],
    descriptions: Path,
    definitions: Path,
    texts: dict[str, Any],
    target: Path,
    ids: dict[str, str],
    embedder: Embedder,
) -> None:
    """`texts` holds the descriptions that the model wrote. What people wrote comes first.

    `ids` says what the index is made from, by the name of each part.
    """
    data = sqlite3.connect(f"{warehouse.resolve().as_uri()}?mode=ro", uri=True)
    data.text_factory = lambda raw: raw.decode("utf-8", "replace")
    try:
        with new_index(target, embedder, ids) as index:
            for source in sources:
                for table in table_names(source):
                    explained = _explain(descriptions, texts, table)
                    _add_table(index, data, source.stem, table, explained)
            names = {source.stem for source in sources}
            notes = json.loads(definitions.read_text("utf-8")) if definitions.exists() else []
            for note in notes:
                if note["source"] in names:
                    index.add_definition(note["text"])
    finally:
        data.close()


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


@dataclass
class Explained:
    """What is known about a table. Columns are listed by `column_key`."""

    about: str
    other_words: list[str]
    columns: dict[str, str]
    guessed: set[str]  # Columns that only the model has explained.
    column_words: dict[str, list[str]]


def _explain(descriptions: Path, texts: dict[str, Any], table: str) -> Explained:
    written = texts.get(table, {})
    notes = read_notes(descriptions, table)
    columns = {column_key(name): text for name, text in written.get("columns", {}).items()}
    return Explained(
        about=known(written.get("description")),
        other_words=written.get("other_words", []),
        columns={name: known(text.get("meaning")) for name, text in columns.items()} | notes,
        guessed=set() if written.get("checked") else columns.keys() - notes.keys(),
        column_words={name: text.get("other_words", []) for name, text in columns.items()},
    )


def _add_table(
    index: IndexBuilder, data: sqlite3.Connection, source: str, name: str, explained: Explained
) -> None:
    table = read_table(data, name)
    # The values come first, because the schema text says whether all of them were stored.
    listed = {column.name: _store_values(index, data, name, column) for column in table.columns}
    columns = {}
    for column in table.columns:
        key = column_key(column.name)
        columns[column.name] = [
            explained.columns.get(key, ""),
            *explained.column_words.get(key, []),
        ]
    index.add_table(
        source=source,
        name=name,
        schema_text=_schema_text(table, explained, listed),
        description=explained.about,
        # Only for search. A wrong one must not mislead the model that answers.
        other_words=explained.other_words,
        columns=columns,
        links=[key[2] for key in table.foreign_keys],
    )


def _schema_text(table: Table, explained: Explained, listed: dict[str, list[str]]) -> str:
    lines = []
    for column in table.columns:
        key = column_key(column.name)
        meaning = shorten(explained.columns.get(key, "")).rstrip(".")
        comment = [f"probably: {meaning}" if meaning and key in explained.guessed else meaning]
        if values := listed[column.name]:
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
    header = f"{table.rows} rows" + (f". {explained.about}" if explained.about else "")
    return f"CREATE TABLE {quote(table.name)} ( -- {header}\n{body}\n);"


def _store_values(
    index: IndexBuilder, data: sqlite3.Connection, table: str, column: Column
) -> list[str]:
    """Returns the values to list in the schema: all of them if they are few, otherwise none."""
    if not re.search("char|text|clob", column.kind.lower()):
        return []
    values = _distinct(data, table, column.name)
    # Enough to see one value too many, even if NULL and the empty text are among the first. The
    # index does not store those two, so they are not listed either.
    first = list(islice(values, MAX_LISTED + 3))
    all_stored = index.add_values(table, column.name, chain(first, values))
    few = [value for value in first if value is not None and value != ""]
    return few if all_stored and len(few) <= MAX_LISTED else []


def _distinct(data: sqlite3.Connection, table: str, column: str) -> Iterator:
    rows = data.execute(f"SELECT DISTINCT {quoted(column)} FROM {quoted(table)}")
    return (value for (value,) in rows)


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
