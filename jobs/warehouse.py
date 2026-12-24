"""Merges SQLite files into one warehouse."""

import sqlite3
from pathlib import Path


def build_warehouse(sources: list[Path], target: Path) -> None:
    partial = target.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    db = sqlite3.connect(partial)
    try:
        # A crash leaves only the partial file behind, so journaling would be wasted work.
        db.execute("PRAGMA journal_mode = OFF")
        db.execute("PRAGMA synchronous = OFF")
        for source in sources:
            db.execute("ATTACH ? AS source", (str(source),))
            objects = db.execute(
                """SELECT type, name, sql FROM source.sqlite_master
                   WHERE type IN ('table', 'index') AND sql IS NOT NULL
                     AND name NOT LIKE 'sqlite_%'
                   ORDER BY type = 'index'"""
            ).fetchall()
            for kind, name, sql in objects:
                db.execute(sql)  # Fails if two sources use the same table name.
                if kind == "table":
                    db.execute(f'INSERT INTO main."{name}" SELECT * FROM source."{name}"')
            db.commit()
            db.execute("DETACH source")
        db.execute("ANALYZE")
        db.commit()
    finally:
        db.close()
    partial.replace(target)
