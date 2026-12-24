"""The only code that opens the warehouse.

Safety does not depend on reading the query text. The file is opened read-only, and SQLite's
authorizer refuses every action except reading an allowed table.
"""

import math
import sqlite3
import time
from pathlib import Path

from contracts.sql import Cell, RunResponse, SqlError
from services.sql.checker import Schema, check_statement, suggest, text_filters

ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
MAX_VALUE_BYTES = 10_000_000
MAX_CELL_CHARACTERS = 2_000


class Warehouse:
    def __init__(self, path: Path, timeout_seconds: float = 10):
        self.uri = f"{path.resolve().as_uri()}?mode=ro"
        self.timeout_seconds = timeout_seconds
        self.schema = self._read_schema()
        self.allowed_tables = {name.lower() for name in self.schema}

    def run(self, sql: str, max_rows: int = 100) -> RunResponse:
        statement, error = check_statement(sql)
        if statement is None:
            return RunResponse(error=error)

        started = time.perf_counter()
        deadline = started + self.timeout_seconds
        connection = self._connect()
        connection.set_authorizer(self._authorize)
        connection.set_progress_handler(lambda: time.perf_counter() > deadline, 10_000)
        # EXPLAIN compiles the query without running it, which separates a bad query from one
        # that fails while running.
        compiled = False
        try:
            connection.execute(f"EXPLAIN {sql}").close()
            compiled = True
            cursor = connection.execute(sql)
            rows = cursor.fetchmany(max_rows + 1)
            columns = [column[0] for column in cursor.description]
        except sqlite3.Error as exception:
            return RunResponse(error=self._describe(exception, compiled, statement))
        finally:
            connection.close()

        return RunResponse(
            columns=columns,
            rows=[[_to_cell(value) for value in row] for row in rows[:max_rows]],
            truncated=len(rows) > max_rows,
            filters=text_filters(statement, self.schema),
            elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
        )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.uri, uri=True, check_same_thread=False)
        connection.text_factory = lambda raw: raw.decode("utf-8", "replace")
        # By default SQLite reads a misspelled "column" as text, and the query silently returns
        # nothing. These settings turn it into an error.
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DDL, False)
        connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
        connection.execute("PRAGMA temp_store = MEMORY")
        return connection

    def _read_schema(self) -> Schema:
        connection = self._connect()
        try:
            names = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            return {
                name: [
                    row[0]
                    for row in connection.execute("SELECT name FROM pragma_table_info(?)", (name,))
                ]
                for (name,) in names
            }
        finally:
            connection.close()

    def _authorize(self, action: int, first, second, database, trigger) -> int:
        if action in ALLOWED_ACTIONS:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            name = (first or "").lower()
            # With an empty column name, SQLite may be naming a WITH clause and not a table.
            is_alias = second == "" and not name.startswith(("sqlite_", "pragma_"))
            if name in self.allowed_tables or is_alias:
                return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def _describe(self, exception: sqlite3.Error, compiled: bool, statement) -> SqlError:
        message = str(exception)
        if message == "interrupted":
            return SqlError(
                kind="timeout", message=f"Stopped after {self.timeout_seconds:g} seconds."
            )
        if "not authorized" in message or "prohibited" in message:
            return SqlError(kind="forbidden", message=f"Not allowed: {message}.")
        if compiled:
            return SqlError(kind="runtime", message=message)
        return SqlError(
            kind="invalid", message=message, suggestion=suggest(message, statement, self.schema)
        )


def _to_cell(value) -> Cell:
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, str) and len(value) > MAX_CELL_CHARACTERS:
        return value[:MAX_CELL_CHARACTERS] + "…"
    return value
