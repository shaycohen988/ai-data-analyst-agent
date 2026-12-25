"""Searches tables, definitions and stored values in index.db, which `jobs.prepare` creates.

Tables are found in two ways. Words find exact names and terms. Meaning finds what the question says
differently. Each has places of its own in the result, because one ranking made of both loses tables
that only one of them finds.
"""

import sqlite3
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
            (model,) = db.execute("SELECT model FROM embedding").fetchone()
            if model != embedder.name:
                raise ValueError(f"The index was built with {model}, not with {embedder.name}.")
            rows = db.execute("SELECT id, name, schema_text FROM tables").fetchall()
            self.names = {id_: name for id_, name, _ in rows}
            self.schemas = {name: text for _, name, text in rows}
            self.links: dict[str, list[str]] = {}
            for source, target in db.execute("SELECT source, target FROM links ORDER BY target"):
                self.links.setdefault(source, []).append(target)
            vectors = db.execute("SELECT table_id, vector FROM vectors").fetchall()
        self.owners = np.array([id_ for id_, _ in vectors])
        self.vectors = np.array([np.frombuffer(vector, np.float32) for _, vector in vectors])

    @property
    def table_count(self) -> int:
        return len(self.names)

    def _connect(self) -> "_Connection":
        return _Connection(self.uri)

    def search(
        self, query: str, tables: int = 4, definitions: int = 5, by: By = "both"
    ) -> SearchResponse:
        if tables and self.table_count <= self.small:
            tables, by = self.table_count, "both"
        with self._connect() as db:
            by_words = self._by_words(db, query) if by != "meaning" else []
            by_meaning = self._by_meaning(query) if by != "words" else []
            for_words = tables if by == "words" else (tables + 1) // 2 if by == "both" else 0
            chosen = list(dict.fromkeys(by_words[:for_words] + by_meaning))[:tables]
            notes = self._definitions(db, query)[:definitions]
        # Join tables rarely share words with the question. Foreign keys lead to them.
        linked = {link for name in chosen for link in self.links.get(name, [])} - set(chosen)
        return SearchResponse(
            tables=[Table(name=name, schema_text=self.schemas[name]) for name in chosen]
            + [Table(name=n, schema_text=self.schemas[n], linked=True) for n in sorted(linked)],
            definitions=[Definition(id=id_, text=text) for id_, text in notes],
            all_tables=sorted(self.schemas),
        )

    def _definitions(self, db: sqlite3.Connection, query: str) -> list[tuple[int, str]]:
        """By words only. Searching definitions by meaning found fewer of the right ones."""
        if not (match := keyword_query(query)):
            return []
        return db.execute(
            """SELECT d.id, d.text FROM definitions_fts f JOIN definitions d ON d.id = f.rowid
               WHERE definitions_fts MATCH ? ORDER BY bm25(definitions_fts), d.id LIMIT 10""",
            (match,),
        ).fetchall()

    def _by_words(self, db: sqlite3.Connection, query: str) -> list[str]:
        if not (match := keyword_query(query)):
            return []
        hits = db.execute(
            f"""SELECT rowid FROM tables_fts WHERE tables_fts MATCH ?
                ORDER BY bm25(tables_fts, 1, {ABOUT_WEIGHT}), rowid""",
            (match,),
        )
        return [self.names[id_] for (id_,) in hits]

    def _by_meaning(self, query: str) -> list[str]:
        """All tables. A table is as close as the closest of its columns, names and description."""
        if not self.names:
            return []
        order = np.argsort(-(self.vectors @ self.embedder.question(query)), kind="stable")
        return list(dict.fromkeys(self.names[id_] for id_ in self.owners[order].tolist()))

    def tables(self, names: set[str]) -> list[Table]:
        """Named tables, for the experiment that skips search."""
        found = sorted(name for name in self.schemas if name.lower() in names)
        return [Table(name=name, schema_text=self.schemas[name]) for name in found]

    def values(
        self, text: str, table: str | None = None, column: str | None = None, limit: int = 5
    ) -> ValuesResponse:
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
