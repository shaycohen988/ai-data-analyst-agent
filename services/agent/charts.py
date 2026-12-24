"""Chooses and checks charts. The model never writes chart code."""

import re
from typing import Literal

from contracts.agent import Chart, QueryResult
from contracts.sql import Cell

MAX_CATEGORIES = 20
DATE = re.compile(r"\d{4}(-\d{2}){0,2}([ T].*)?")

Kind = Literal["number", "date", "category"]
ChartType = Literal["bar", "line", "scatter"]


def pick(result: QueryResult) -> Chart | None:
    """The chart that fits the shape of the result, or None for a table only."""
    if len(result.rows) == 1 and len(result.columns) == 1:
        is_number = isinstance(result.rows[0][0], int | float)
        title = result.columns[0]
        return Chart(type="number", query=result.id, title=title) if is_number else None
    if len(result.columns) != 2:
        return None
    x, y = result.columns
    kinds = kind(result, x), kind(result, y)
    if kinds == ("number", "category"):
        x, y, kinds = y, x, ("category", "number")
    types: dict[tuple[Kind, Kind], ChartType] = {
        ("category", "number"): "bar",
        ("date", "number"): "line",
        ("number", "number"): "scatter",
    }
    type_ = types.get(kinds)
    if type_ is None or problem(result, type_, x, y):
        return None
    return build(result, type_, x, y, title=f"{y} by {x}")


def problem(result: QueryResult, type_: ChartType, x: str, y: str) -> str | None:
    """Why this chart would mislead or fail, in words that the model can act on."""
    for column in (x, y):
        if column not in result.columns:
            return f"{result.id} has no column {column!r}. Columns: {', '.join(result.columns)}."
    if len(result.rows) < 2:
        return "A chart needs at least 2 rows."
    if result.truncated:
        return "The result was cut off, so a chart would hide the rest. Aggregate it first."
    if kind(result, y) != "number":
        return f"The y column must hold numbers, and {y!r} does not."
    if type_ == "scatter" and kind(result, x) != "number":
        return f"A scatter plot needs numbers on both axes, and {x!r} does not hold numbers."
    if type_ == "line" and kind(result, x) == "category":
        return f"A line needs dates or numbers on the x axis. Use a bar chart for {x!r}."
    if type_ == "bar":
        categories = _column(result, x)
        if len(categories) > MAX_CATEGORIES:
            return f"{len(categories)} bars are too many to read. The limit is {MAX_CATEGORIES}."
    if type_ != "scatter" and len(set(_column(result, x))) < len(result.rows):
        return f"{x!r} repeats, so its values cannot be placed on one axis. Group by it first."
    return None


def build(result: QueryResult, type_: ChartType, x: str, y: str, title: str) -> Chart:
    values = [
        {"x": a, "y": b}
        for a, b in zip(_column(result, x), _column(result, y), strict=True)
        if b is not None
    ]
    x_type = {"number": "quantitative", "date": "temporal", "category": "nominal"}[kind(result, x)]
    if type_ == "bar":
        # Horizontal bars leave room for long names. `sort: null` keeps the order of the query.
        encoding = {
            "y": {"field": "x", "type": "nominal", "title": x, "sort": None},
            "x": {"field": "y", "type": "quantitative", "title": y},
        }
    else:
        zero = {"zero": False}
        encoding = {
            "x": {"field": "x", "type": x_type, "title": x, "scale": zero}
            if x_type == "quantitative"
            else {"field": "x", "type": x_type, "title": x},
            "y": {"field": "y", "type": "quantitative", "title": y, "scale": zero},
        }
    encoding["tooltip"] = [
        {"field": "x", "type": "nominal", "title": x},
        {"field": "y", "type": "quantitative", "title": y},
    ]
    if x_type == "temporal":  # A year such as 1994 must be text, or it is read as milliseconds.
        values = [{"x": str(value["x"]), "y": value["y"]} for value in values]
    spec = {
        "$schema": "https://vega.github.io/schema/vega-lite/v6.json",
        "data": {"values": values},
        "mark": {"line": {"type": "line", "point": True}, "scatter": "point"}.get(type_, type_),
        "encoding": encoding,
    }
    return Chart(type=type_, query=result.id, title=title, spec=spec)


def kind(result: QueryResult, column: str) -> Kind:
    values = [value for value in _column(result, column) if value is not None]
    if values and all(isinstance(value, int | float) for value in values):
        if re.search(r"(^id|_id|Id|ID)$", column):
            return "category"  # An id is a name that happens to be written in digits.
        is_year = "year" in column.lower() and all(1000 <= value <= 2999 for value in values)
        return "date" if is_year else "number"
    if values and all(isinstance(value, str) and DATE.fullmatch(value) for value in values):
        return "date"
    return "category"


def _column(result: QueryResult, name: str) -> list[Cell]:
    position = result.columns.index(name)
    return [row[position] for row in result.rows]
