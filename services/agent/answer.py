"""Turns query results into text, and refuses numbers that no result contains."""

import re

from contracts.agent import QueryResult
from contracts.sql import Cell
from services.agent import prompts
from services.agent.run import Run

# A number that is not part of a name such as `q1` or `A3`.
NUMBER = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?")


def describe(run: Run, result: QueryResult) -> str:
    """One sentence about the result. The model writes it, and code checks it."""
    if not run.request.settings.write_text:
        return fixed_text(result)
    text = run.ask_model(prompts.describe(run.request.question, result)).text.strip()
    if not text or unsupported_numbers(text, [result], run.request.question):
        return fixed_text(result)
    return text


def fixed_text(result: QueryResult) -> str:
    if not result.rows:
        return "The query returned no rows."
    if len(result.rows) == 1 and len(result.columns) == 1:
        return f"The answer is {show(result.rows[0][0])}."
    count = f"the first {len(result.rows)} rows" if result.truncated else f"{len(result.rows)} rows"
    return f"The query returned {count}."


def unsupported_numbers(text: str, results: list[QueryResult], question: str = "") -> list[str]:
    """Numbers in the text that appear in none of the results, their SQL, or the question."""
    cells = [cell for result in results for row in result.rows for cell in row]
    values = [float(cell) for cell in cells if isinstance(cell, int | float)]
    values += [float(len(result.rows)) for result in results if not result.truncated]
    written = " ".join([question, *(result.sql for result in results), *map(_text, cells)])
    values += [_parse(number)[0] for number in re.findall(r"\d+(?:\.\d+)?", written)]
    return [number for number in NUMBER.findall(text) if not _matches(number, values)]


def _text(cell: Cell) -> str:
    return cell if isinstance(cell, str) else ""


def _parse(number: str) -> tuple[float, int]:
    plain = number.replace(",", "")
    return float(plain), len(plain.partition(".")[2])


def _matches(number: str, values: list[float]) -> bool:
    """Accepts rounding, a dropped minus sign, and a share written as a percentage."""
    wanted, decimals = _parse(number)
    # Half a unit of the last digit shown, so 11.3 stands for anything from 11.25 to 11.35.
    tolerance = 0.5 * 10**-decimals + 1e-9
    return any(
        abs(abs(value) - wanted) <= tolerance or abs(abs(value) * 100 - wanted) <= tolerance
        for value in values
    )


def show(cell: Cell) -> str:
    if cell is None:
        return "empty"
    if isinstance(cell, float):
        return f"{cell:,.2f}".rstrip("0").rstrip(".")
    return f"{cell:,}" if isinstance(cell, int) else cell
