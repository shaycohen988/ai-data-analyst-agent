"""What code can say for certain about a table. The model's text explains it, never replaces it."""

import csv
import glob
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

MAX_NOTE_LENGTH = 240
DATE = re.compile(r"\d{4}(-\d\d.*)?")


@dataclass
class Column:
    name: str
    kind: str
    missing: int = 0
    span: tuple | None = None  # Lowest and highest, for numbers and dates.
    examples: list = field(default_factory=list)

    def facts(self) -> list[str]:
        found = []
        if self.span:
            found.append(f"range {literal(self.span[0])} to {literal(self.span[1])}")
        if self.missing:
            found.append(f"{self.missing} missing")
        return found


@dataclass
class Table:
    name: str
    rows: int
    columns: list[Column]
    primary_key: list[str]
    foreign_keys: list[tuple]  # As SQLite lists them: (id, seq, table, from, to, ...).


def read_table(db: sqlite3.Connection, name: str) -> Table:
    # Unlike table_info, this includes generated columns.
    found = db.execute(f"PRAGMA table_xinfo({quoted(name)})").fetchall()
    foreign_keys = db.execute(f"PRAGMA foreign_key_list({quoted(name)})").fetchall()
    primary_key = [column[1] for column in sorted(found, key=lambda c: c[5]) if column[5]]
    keys = {*primary_key, *(key[3] for key in foreign_keys)}

    parts = ["count(*)"]
    for column in found:
        parts += [f"{function}({quoted(column[1])})" for function in ("count", "min", "max")]
    # SQLite allows 2,000 results per query, and a table can have more columns than that needs.
    rows, *numbers = _in_pieces(db, name, parts)

    columns = []
    for position, (_, column, kind, *_) in enumerate(found):
        present, low, high = numbers[3 * position : 3 * position + 3]
        examples = db.execute(
            f"SELECT DISTINCT {quoted(column)} FROM {quoted(name)} "
            f"WHERE {quoted(column)} IS NOT NULL LIMIT 2"
        )
        columns.append(
            Column(
                name=column,
                kind=kind,
                missing=rows - present,
                span=(low, high) if column not in keys and _has_span(column, low, high) else None,
                examples=[value for (value,) in examples],
            )
        )
    return Table(name, rows, columns, primary_key, foreign_keys)


def _in_pieces(db: sqlite3.Connection, table: str, parts: list[str], size: int = 900) -> list:
    results = []
    for start in range(0, len(parts), size):
        columns = ", ".join(parts[start : start + size])
        results += db.execute(f"SELECT {columns} FROM {quoted(table)}").fetchone()
    return results


def _has_span(column: str, low, high) -> bool:
    if low == high or re.search(r"(^|_| )id$|[a-z]I[dD]$", column):
        return False
    if isinstance(low, str) and isinstance(high, str):
        return bool(DATE.fullmatch(low) and DATE.fullmatch(high))
    return isinstance(low, int | float) and isinstance(high, int | float)


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def literal(value) -> str:
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, str):
        short = value if len(value) <= 40 else value[:40] + "…"
        return "'" + " ".join(short.split()).replace("'", "''") + "'"
    return str(value)


def column_key(name: str) -> str:
    """The name without case and outer spaces, which people and the model may write differently.

    Whatever is written about a column is found by it.
    """
    return name.strip().lower()


def read_notes(descriptions: Path, table: str) -> dict[str, str]:
    """What people wrote about the columns of a table, by `column_key`.

    The files are in the format that BIRD uses. A table name exists only once, so it does not
    matter which source it came from.
    """
    path = next(descriptions.glob(f"*/{glob.escape(table)}.csv"), None)
    if path is None:
        return {}
    notes = {}
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as file:
        for row in csv.DictReader(file):
            parts = [row.get("column_description"), row.get("value_description")]
            text = ". ".join(" ".join(part.split()) for part in parts if part and part.strip())
            if text:
                notes[column_key(row["original_column_name"])] = text
    return notes


def shorten(text: str) -> str:
    if len(text) <= MAX_NOTE_LENGTH:
        return text
    return text[:MAX_NOTE_LENGTH].rsplit(" ", 1)[0] + " …"
