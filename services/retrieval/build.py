"""Builds index.db from facts about the data. `services.retrieval.index` searches it.

These two modules are the only ones that know how the file is laid out. This one does not import
`contracts`, because the image of the prepare job does not hold them.
"""

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

from services.retrieval.embed import Embedder
from services.retrieval.text import normalize, words

MAX_DISTINCT = 20_000  # A column with more values holds free text or ids, not categories.
MAX_VALUE_LENGTH = 80

# UNINDEXED columns are only stored. The others are what a search looks at.
SCHEMA = """
CREATE VIRTUAL TABLE tables USING fts5(
    names, about, table_name UNINDEXED, schema_text UNINDEXED, tokenize = 'porter unicode61'
);
CREATE TABLE vectors (table_id INTEGER, vector BLOB);
CREATE TABLE links (source TEXT, target TEXT, PRIMARY KEY (source, target));
CREATE VIRTUAL TABLE definitions USING fts5(
    body, text UNINDEXED, vector UNINDEXED, tokenize = 'porter unicode61'
);
CREATE TABLE value_columns (id INTEGER PRIMARY KEY, table_name TEXT, column_name TEXT);
CREATE TABLE stored_values (id INTEGER PRIMARY KEY, column_id INTEGER, value TEXT, plain TEXT);
CREATE VIRTUAL TABLE values_fts USING fts5(
    plain, content = '', detail = none, tokenize = 'trigram'
);
CREATE TABLE built_from (part TEXT PRIMARY KEY, id TEXT);
"""


class IndexBuilder:
    """Takes the facts one after another. Made by `new_index`.

    The order of tables and of definitions matters: it decides ties in the ranking.
    """

    def __init__(self, db: sqlite3.Connection, embedder: Embedder):
        self._db = db
        self._embedder = embedder
        self._tables: dict[str, str] = {}  # Lower-case name -> name.
        self._links: list[tuple[str, str]] = []
        self._passages: list[tuple[int, str]] = []  # The id of a table, and a text to find it by.
        self._definitions: list[str] = []

    def add_values(self, table: str, column: str, values: Iterable) -> bool:
        """Stores the distinct values of a column. Returns whether all of them were stored.

        NULL and empty texts are never stored, and do not count as left out. No more is read than
        needed, so `values` can be a query on a column of any size.
        """
        found = list(islice(values, MAX_DISTINCT + 1))
        if len(found) > MAX_DISTINCT:
            return False
        found = [value for value in found if value is not None and value != ""]
        stored = [v for v in found if isinstance(v, str) and len(v) <= MAX_VALUE_LENGTH]
        if stored:
            row = self._db.execute(
                "INSERT INTO value_columns (table_name, column_name) VALUES (?, ?)", (table, column)
            )
            self._db.executemany(
                "INSERT INTO stored_values (column_id, value, plain) VALUES (?, ?, ?)",
                ((row.lastrowid, value, normalize(value)) for value in stored),
            )
        return len(stored) == len(found)

    def add_table(
        self,
        *,
        source: str,
        name: str,
        schema_text: str,
        description: str,
        other_words: list[str],
        columns: dict[str, list[str]],
        links: list[str],
    ) -> None:
        """`schema_text` is stored as it is. The rest is what the table can be found by.

        `columns` holds every column, with the texts that say what it means. `links` names the
        tables that this one refers to. They can be added later, and unknown ones are ignored.
        """
        names = " ".join(words(part) for part in [source, name, *columns])
        about = list(filter(None, [description, *other_words]))
        passages = [f"{name}: {names}"]
        if about:
            passages.append(f"{words(name)}: {'. '.join(about)}")
        for column, texts in columns.items():
            meaning = list(filter(None, texts))
            about += meaning
            passages.append(f"{words(name)}, {words(column)}: {'. '.join(meaning)}")
        row = self._db.execute(
            "INSERT INTO tables (names, about, table_name, schema_text) VALUES (?, ?, ?, ?)",
            (names, words(" ".join(about)), name, schema_text),
        )
        self._tables[name.lower()] = name
        self._links += [(name, target) for target in links]
        self._passages += [(row.lastrowid, passage) for passage in passages]

    def add_definition(self, text: str) -> None:
        self._definitions.append(text)

    def _finish(self, ids: dict[str, str]) -> None:
        """Writes what needs all the facts. Many texts at once are embedded faster."""
        vectors = self._embedder.passages([text for _, text in self._passages])
        self._db.executemany(
            "INSERT INTO vectors VALUES (?, ?)",
            (
                (id_, vector.tobytes())
                for (id_, _), vector in zip(self._passages, vectors, strict=True)
            ),
        )
        for name, link in self._links:
            target = self._tables.get(link.lower())
            if target and target != name:
                self._db.executemany(
                    "INSERT OR IGNORE INTO links VALUES (?, ?)", [(name, target), (target, name)]
                )
        vectors = self._embedder.passages(self._definitions)
        self._db.executemany(
            "INSERT INTO definitions (body, text, vector) VALUES (?, ?, ?)",
            (
                (words(text), text, vector.tobytes())
                for text, vector in zip(self._definitions, vectors, strict=True)
            ),
        )
        self._db.execute("CREATE INDEX stored_values_plain ON stored_values (plain)")
        self._db.execute("CREATE INDEX stored_values_column ON stored_values (column_id)")
        self._db.execute(
            "INSERT INTO values_fts (rowid, plain) SELECT id, plain FROM stored_values"
        )
        parts = ids | {"embedding": self._embedder.name}
        self._db.executemany("INSERT INTO built_from VALUES (?, ?)", parts.items())


@contextmanager
def new_index(target: Path, embedder: Embedder, ids: dict[str, str]) -> Iterator[IndexBuilder]:
    """Replaces the index at `target` once the block has ended without an error.

    `ids` says what the index is made from, by the name of each part. `built_from` returns it.
    """
    partial = target.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    db = sqlite3.connect(partial)
    try:
        # A crash leaves only the partial file behind, so journaling would be wasted work.
        db.execute("PRAGMA journal_mode = OFF")
        db.execute("PRAGMA synchronous = OFF")
        db.executescript(SCHEMA)
        builder = IndexBuilder(db, embedder)
        yield builder
        builder._finish(ids)
        db.commit()
    finally:
        db.close()
    partial.replace(target)


def built_from(index: Path) -> dict[str, str]:
    """The ids stored in an index, or nothing if it is missing, old or damaged."""
    if not index.exists():
        return {}
    db = sqlite3.connect(f"{index.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return dict(db.execute("SELECT part, id FROM built_from"))
    except sqlite3.Error:
        return {}
    finally:
        db.close()
