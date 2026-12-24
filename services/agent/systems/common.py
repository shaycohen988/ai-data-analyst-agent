"""Steps that all three systems share."""

import re
import time
from collections.abc import Generator

from contracts.agent import QueryResult, Step
from contracts.retrieval import SearchResponse
from services.agent import charts
from services.agent.answer import describe
from services.agent.run import Run, Solution


def first_search(run: Run) -> Generator[Step, None, SearchResponse]:
    """Always done by code, so that every system starts with the same information."""
    started = time.perf_counter()
    settings = run.request.settings
    if settings.context is not None:
        found = run.remember(settings.context)
    else:
        found = run.search(run.request.question, settings.tables, settings.definitions)
    names = ", ".join(table.name for table in found.tables) or "none"
    notes = "".join(f"\nDefinition: {definition.text}" for definition in found.definitions)
    yield run.step("search", f"Tables: {names}{notes}", by="code", started=started)
    return found


def extract_sql(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    blocks = re.findall(r"```(?:sql|sqlite)?\s*\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    return (blocks[-1] if blocks else text).strip()


def answer_with(run: Run, result: QueryResult) -> Solution:
    started = time.perf_counter()
    text = describe(run, result)
    chart = charts.pick(result)
    yield run.step("write_answer", text, by="code", started=started)
    return run.answered(text, queries=[result], charts=[chart] if chart else [])
