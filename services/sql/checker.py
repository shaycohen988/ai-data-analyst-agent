"""Checks that need only the query text and the schema.

`check_statement` allows exactly one SELECT. `text_filters` lists the text values that a query
filters on, so that the caller can check whether those values exist.
"""

import difflib
import re

import sqlglot
from sqlglot import exp

from contracts.sql import SqlError, TextFilter

Schema = dict[str, list[str]]  # table name -> column names


def check_statement(sql: str) -> tuple[exp.Query | None, SqlError | None]:
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except sqlglot.errors.SqlglotError as error:
        first_line = str(error).splitlines()[0]
        return None, SqlError(kind="invalid", message=f"Syntax error: {first_line}")
    if len(statements) != 1:
        return None, SqlError(kind="not_select", message="Send exactly one statement.")
    statement = statements[0]
    if not isinstance(statement, exp.Query):
        return None, SqlError(kind="not_select", message="Only SELECT queries are allowed.")
    return statement, None


def text_filters(statement: exp.Query, schema: Schema) -> list[TextFilter]:
    """Finds `column = 'text'` and `column IN ('text', ...)`.

    A column that cannot be tied to one table is skipped: a missing check is better than a wrong
    warning.
    """
    tables = {name.lower(): name for name in schema}
    used: dict[str, str] = {}  # alias or name -> table name
    for table in statement.find_all(exp.Table):
        if real := tables.get(table.name.lower()):
            used[table.alias_or_name.lower()] = real

    def resolve(column: exp.Column) -> tuple[str, str] | None:
        if column.table:
            candidates = {used[column.table.lower()]} if column.table.lower() in used else set()
        else:
            candidates = set(used.values())
        found = [
            (table, name)
            for table in candidates
            for name in schema[table]
            if name.lower() == column.name.lower()
        ]
        return found[0] if len(found) == 1 else None

    filters = []
    for node in statement.find_all(exp.EQ, exp.In):
        if isinstance(node, exp.EQ):
            left, right = node.this, node.expression
            column, values = (left, [right]) if isinstance(left, exp.Column) else (right, [left])
        else:
            column, values = node.this, node.expressions
        if not isinstance(column, exp.Column) or not (target := resolve(column)):
            continue
        for value in values:
            if isinstance(value, exp.Literal) and value.is_string:
                filters.append(TextFilter(table=target[0], column=target[1], value=value.this))
    return filters


def suggest(message: str, statement: exp.Query, schema: Schema) -> str | None:
    """Turns SQLite's "no such ..." into a hint that names what does exist."""
    if match := re.search(r"no such table: (\S+)", message):
        close = difflib.get_close_matches(match[1], schema, n=3, cutoff=0.5)
        return f"Similar tables: {', '.join(close)}." if close else None

    if not (match := re.search(r'no such column: "?([^"]+?)"?(?: - |$)', message)):
        return None
    missing = match[1].split(".")[-1].strip()
    used = {table.name.lower() for table in statement.find_all(exp.Table)}
    names = {name for name in schema if name.lower() in used}
    pairs = [(table, column) for table in names for column in schema[table]]
    close = difflib.get_close_matches(
        missing.lower(), {column.lower() for _, column in pairs}, n=3, cutoff=0.6
    )
    hits = [f"{table}.{column}" for table, column in pairs if column.lower() in close]
    if hits:
        return f"Similar columns: {', '.join(sorted(hits))}."
    elsewhere = [t for t in schema if missing.lower() in (c.lower() for c in schema[t])]
    if elsewhere:
        return f"{missing} is a column of: {', '.join(sorted(elsewhere)[:5])}."
    return None
