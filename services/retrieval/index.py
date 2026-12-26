"""Searches tables, definitions and stored values in index.db, which `build.py` writes.

Tables and definitions are found in two ways. Words find exact names and terms. Meaning finds what
the question says differently. Each has places of its own in the result, because one ranking made of
both loses what only one of them finds.
"""

import sqlite3
from collections.abc import Iterable
from difflib import SequenceMatcher
from pathlib import Path
from typing import Literal

import numpy as np

from contracts.retrieval import (
    Definition,
    SearchResponse,
    Table,
    ValueMatch,
    ValuesResponse,
)
from services.retrieval.build import MAX_VALUE_LENGTH
from services.retrieval.embed import Embedder
from services.retrieval.text import keyword_query, normalize, trigram_query

CANDIDATES = 200
MIN_SIMILARITY = 0.4
ABOUT_WEIGHT = 0.3  # A word in a description counts less than one in a name.
SMALL = 5  # With so few tables, choosing can only go wrong. Every search returns them all.

By = Literal["both", "words", "meaning"]


class Index:
    def __init__(self, path: Path, embedder: Embedder, small: int = SMALL):
        self.uri = f"{path.resolve().as_uri()}?mode=ro"
        self.embedder = embedder
        self.small = small
        with self._connect() as db:
            model = dict(db.execute("SELECT part, id FROM built_from")).get("embedding")
            if model != embedder.name:
                raise ValueError(f"The index was built with {model}, not with {embedder.name}.")
            rows = db.execute("SELECT rowid, table_name, schema_text FROM tables").fetchall()
            self.names = {id_: name for id_, name, _ in rows}
            self.schemas = {name: text for _, name, text in rows}
            self.links: dict[str, list[str]] = {}
            for source, target in db.execute("SELECT source, target FROM links ORDER BY target"):
                self.links.setdefault(source, []).append(target)
            self.vectors = _Vectors(db.execute("SELECT table_id, vector FROM vectors"))
            self.notes = dict(db.execute("SELECT rowid, text FROM definitions"))
            self.note_vectors = _Vectors(db.execute("SELECT rowid, vector FROM definitions"))

    @property
    def table_count(self) -> int:
        return len(self.names)

    def _connect(self) -> "_Connection":
        return _Connection(self.uri)

    def search(
        self, query: str, tables: int = 4, definitions: int = 5, by: By = "both"
    ) -> SearchResponse:
        by_for_tables = by
        if tables and self.table_count <= self.small:
            tables, by_for_tables = self.table_count, "both"
        question = self.embedder.question(query)
        with self._connect() as db:
            table_ids = _share(
                tables, by_for_tables, _tables_by_words(db, query), self.vectors.closest(question)
            )
            note_ids = _share(
                definitions, by, _notes_by_words(db, query), self.note_vectors.closest(question)
            )
        chosen = [self.names[id_] for id_ in table_ids]
        # Join tables rarely share words with the question. Foreign keys lead to them.
        linked = {link for name in chosen for link in self.links.get(name, [])} - set(chosen)
        return SearchResponse(
            tables=[Table(name=name, schema_text=self.schemas[name]) for name in chosen]
            + [Table(name=n, schema_text=self.schemas[n], linked=True) for n in sorted(linked)],
            definitions=[Definition(id=id_, text=self.notes[id_]) for id_ in note_ids],
            all_tables=sorted(self.schemas),
        )

    def tables(self, names: set[str]) -> list[Table]:
        """Named tables, for the experiment that skips search."""
        found = sorted(name for name in self.schemas if name.lower() in names)
        return [Table(name=name, schema_text=self.schemas[name]) for name in found]

    def searchable_names(self) -> dict[int, str]:
        """By table id, the words in the names of a table and its columns. For the evaluation."""
        with self._connect() as db:
            return dict(db.execute("SELECT rowid, names FROM tables"))

    def values(
        self, text: str, table: str | None = None, column: str | None = None, limit: int = 5
    ) -> ValuesResponse:
        if len(text) > MAX_VALUE_LENGTH:
            # The index holds no value this long, so it cannot tell whether this one exists.
            return ValuesResponse(indexed=False)
        wanted = normalize(text)
        with self._connect() as db:
            columns = {
                id_: (table_name, column_name)
                for id_, table_name, column_name in db.execute(
                    """SELECT id, table_name, column_name FROM value_columns
                       WHERE (:t IS NULL OR table_name = :t COLLATE NOCASE)
                         AND (:c IS NULL OR column_name = :c COLLATE NOCASE)""",
                    {"t": table, "c": column},
                )
            }
            if not columns:
                return ValuesResponse(indexed=False)
            narrowed = table is not None or column is not None
            inside = f"AND column_id IN ({','.join(map(str, columns))})" if narrowed else ""

            rows = set(
                db.execute(
                    f"SELECT column_id, value, plain FROM stored_values WHERE plain = ? {inside}",
                    (wanted,),
                )
            )
            if pieces := trigram_query(wanted):
                rows.update(
                    db.execute(
                        f"""SELECT v.column_id, v.value, v.plain
                            FROM values_fts f JOIN stored_values v ON v.id = f.rowid
                            WHERE values_fts MATCH ? {inside}
                            ORDER BY bm25(values_fts) LIMIT {CANDIDATES}""",
                        (pieces,),
                    )
                )
            scored = [(_similarity(wanted, plain), id_, value) for id_, value, plain in rows]
            scored = [row for row in scored if row[0] >= MIN_SIMILARITY]
            if not scored and len(columns) == 1:
                # Nothing similar. A short list of what the column holds is still useful.
                few = db.execute(
                    f"SELECT column_id, value FROM stored_values WHERE true {inside} LIMIT 21"
                ).fetchall()
                scored = [(0, id_, value) for id_, value in few] if len(few) <= 20 else []

        scored.sort(key=lambda row: (row[2] != text, -row[0], columns[row[1]], row[2]))
        matches = [
            ValueMatch(table=columns[id_][0], column=columns[id_][1], value=value)
            for _, id_, value in scored[:limit]
        ]
        return ValuesResponse(matches=matches, exact=any(m.value == text for m in matches))


class _Vectors:
    """Vectors and the ids they belong to. A table has several, a definition has one."""

    def __init__(self, rows: Iterable[tuple[int, bytes]]):
        rows = list(rows)
        self.owners = np.array([id_ for id_, _ in rows])
        self.vectors = np.array([np.frombuffer(vector, np.float32) for _, vector in rows])

    def closest(self, question: np.ndarray) -> list[int]:
        """All ids, closest first. An id is as close as the closest of its vectors."""
        if not len(self.owners):
            return []
        order = np.argsort(-(self.vectors @ question), kind="stable")
        return list(dict.fromkeys(self.owners[order].tolist()))


def _share(places: int, by: By, by_words: list[int], by_meaning: list[int]) -> list[int]:
    """Words get half of the places, rounded up. Meaning fills the rest."""
    if by == "words":
        return by_words[:places]
    for_words = (places + 1) // 2 if by == "both" else 0
    return list(dict.fromkeys(by_words[:for_words] + by_meaning))[:places]


def _tables_by_words(db: sqlite3.Connection, query: str) -> list[int]:
    if not (match := keyword_query(query)):
        return []
    hits = db.execute(
        f"""SELECT rowid FROM tables WHERE tables MATCH ?
            ORDER BY bm25(tables, 1, {ABOUT_WEIGHT}), rowid""",
        (match,),
    )
    return [id_ for (id_,) in hits]


def _notes_by_words(db: sqlite3.Connection, query: str) -> list[int]:
    if not (match := keyword_query(query)):
        return []
    hits = db.execute(
        "SELECT rowid FROM definitions WHERE definitions MATCH ? ORDER BY bm25(definitions), rowid",
        (match,),
    )
    return [id_ for (id_,) in hits]


def _similarity(wanted: str, stored: str) -> float:
    ratio = SequenceMatcher(None, wanted, stored).ratio()
    # A word that appears whole inside a longer value is a good match, whatever the lengths.
    return max(ratio, 0.8) if f" {wanted} " in f" {stored} " else ratio


class _Connection:
    """A read-only connection for one request. sqlite3's own `with` does not close it."""

    def __init__(self, uri: str):
        self.db = sqlite3.connect(uri, uri=True, check_same_thread=False)

    def __enter__(self) -> sqlite3.Connection:
        return self.db

    def __exit__(self, *_) -> None:
        self.db.close()
