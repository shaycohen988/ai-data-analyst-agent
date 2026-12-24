"""Searches tables, definitions and stored values in index.db, which `jobs.prepare` creates."""

import sqlite3
from difflib import SequenceMatcher
from pathlib import Path

from contracts.retrieval import (
    Definition,
    SearchResponse,
    Table,
    ValueMatch,
    ValuesResponse,
)
from services.retrieval.text import keyword_query, normalize, trigram_query

CANDIDATES = 200
MIN_SIMILARITY = 0.4


class Index:
    def __init__(self, path: Path):
        self.uri = f"{path.resolve().as_uri()}?mode=ro"
        with self._connect() as db:
            self.table_count = db.execute("SELECT count(*) FROM tables").fetchone()[0]

    def _connect(self) -> "_Connection":
        return _Connection(self.uri)

    def search(self, query: str, tables: int = 5, definitions: int = 3) -> SearchResponse:
        match = keyword_query(query)
        if not match:
            return SearchResponse()
        with self._connect() as db:
            hits = db.execute(
                """SELECT t.name, t.schema_text FROM tables_fts f JOIN tables t ON t.id = f.rowid
                   WHERE tables_fts MATCH ? ORDER BY bm25(tables_fts), t.id LIMIT ?""",
                (match, tables),
            ).fetchall()
            found = {name: Table(name=name, schema_text=text) for name, text in hits}
            # Join tables rarely share words with the question. Foreign keys lead to them.
            for name in list(found):
                for linked, text in db.execute(
                    """SELECT t.name, t.schema_text FROM links l JOIN tables t ON t.name = l.target
                       WHERE l.source = ? ORDER BY t.name""",
                    (name,),
                ):
                    found.setdefault(linked, Table(name=linked, schema_text=text, linked=True))
            notes = db.execute(
                """SELECT d.id, d.text FROM definitions_fts f JOIN definitions d ON d.id = f.rowid
                   WHERE definitions_fts MATCH ? ORDER BY bm25(definitions_fts), d.id LIMIT ?""",
                (match, definitions),
            ).fetchall()
        return SearchResponse(
            tables=list(found.values()),
            definitions=[Definition(id=id_, text=text) for id_, text in notes],
        )

    def tables(self, names: set[str]) -> list[Table]:
        """Named tables, for the experiment that skips search."""
        with self._connect() as db:
            rows = db.execute("SELECT name, schema_text FROM tables ORDER BY name").fetchall()
        return [Table(name=n, schema_text=text) for n, text in rows if n.lower() in names]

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
