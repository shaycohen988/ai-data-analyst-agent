"""The final query of every question passes through here, whatever system wrote it.

The SQL service decides whether a query is allowed and valid. The gate adds two soft checks that
need the result: do the text values in the filters exist, and did any row come back?
"""

from dataclasses import dataclass, field

from contracts.sql import RunResponse, SqlError
from services.agent.clients import SearchUnavailable
from services.agent.run import Run


@dataclass
class Verdict:
    response: RunResponse
    rejection: str | None = None
    warnings: dict[str, str] = field(default_factory=dict)  # kind -> text

    @property
    def problems(self) -> str:
        return self.rejection or " ".join(self.warnings.values())


def check(run: Run, sql: str) -> Verdict:
    response = run.sql(sql)
    if response.error:
        return Verdict(response, rejection=explain(response.error))
    verdict = Verdict(response)
    if missing := missing_values(run, response):
        verdict.warnings["value"] = " ".join(missing)
    if all(cell is None for row in response.rows for cell in row):
        verdict.warnings["empty"] = "The query returned no data."
    return verdict


def explain(error: SqlError) -> str:
    return f"{error.message} {error.suggestion}" if error.suggestion else error.message


def missing_values(run: Run, response: RunResponse) -> list[str]:
    """Text values in the filters of a query that no row has. Usually they are misspelled."""
    problems = []
    for item in response.filters:
        if not item.value or len(item.value) > 200:
            continue
        try:
            found = run.values(item.value, item.table, item.column)
        except SearchUnavailable:
            return []  # The query itself was checked. Only this extra check is lost.
        if found.indexed and not found.exact:
            close = ", ".join(f"'{match.value}'" for match in found.matches)
            hint = f" Closest stored values: {close}." if close else ""
            problems.append(f"No row has {item.table}.{item.column} = '{item.value}'.{hint}")
    return problems
