"""Merges SQLite files into one warehouse."""

import sqlite3
from pathlib import Path


def build_warehouse(sources: list[Path], target: Path) -> None:
    partial = target.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    db = sqlite3.connect(partial)
    owners: dict[str, str] = {}  # table name -> the source it came from
    try:
        # A crash leaves only the partial file behind, so journaling would be wasted work.
        db.execute("PRAGMA journal_mode = OFF")
        db.execute("PRAGMA synchronous = OFF")
        for source in sources:
            db.execute("ATTACH ? AS source", (str(source),))
            # Only plain tables. A full-text index, for example, repeats what a table holds.
            objects = db.execute(
                """SELECT type, name, sql FROM source.sqlite_master
                   WHERE type IN ('table', 'index') AND sql IS NOT NULL
                     AND name NOT LIKE 'sqlite_%'
                     AND tbl_name IN (SELECT name FROM pragma_table_list
                                      WHERE schema = 'source' AND type = 'table')
                   ORDER BY type = 'index'"""
            ).fetchall()
            for kind, name, sql in objects:
                if kind == "table":
                    if other := owners.get(name.lower()):
                        raise ValueError(f"{other} and {source.name} both have a table {name!r}.")
                    owners[name.lower()] = source.name
                db.execute(sql)
                if kind == "table":
                    _copy_rows(db, name)
            db.commit()
            db.execute("DETACH source")
        db.execute("ANALYZE")
        db.commit()
    finally:
        db.close()
    partial.replace(target)


def _copy_rows(db: sqlite3.Connection, table: str) -> None:
    name = _quote(table)
    found = db.execute(
        "SELECT name, hidden FROM pragma_table_xinfo(?, 'source')", (table,)
    ).fetchall()
    if not any(hidden for _, hidden in found):
        # Without column names, SQLite copies whole records, which is much faster.
        db.execute(f"INSERT INTO main.{name} SELECT * FROM source.{name}")
        return
    # SQLite fills in generated columns by itself, and refuses values for them.
    columns = ", ".join(_quote(column) for column, hidden in found if not hidden)
    db.execute(f"INSERT INTO main.{name} ({columns}) SELECT {columns} FROM source.{name}")


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
