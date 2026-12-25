"""System A: one model call writes the SQL. No feedback, no repair."""

import time

from services.agent import gate, prompts
from services.agent.run import Run, Solution
from services.agent.systems.common import answer_with, extract_sql, first_search


def solve(run: Run) -> Solution:
    found = yield from first_search(run)

    started = time.perf_counter()
    messages = prompts.messages(prompts.WRITER, prompts.question(run.request.question, found))
    sql = extract_sql(run.ask_model(messages).text)
    yield run.step("write_sql", sql or "No query.", by="model", started=started, ok=bool(sql))
    if not sql:
        return run.failed("query_rejected")

    started = time.perf_counter()
    verdict = gate.check(run, sql)
    yield run.step(
        "gate", verdict.rejection or "Passed.", by="code", started=started, ok=not verdict.rejection
    )
    if verdict.rejection:
        return run.failed("query_rejected")
    return (yield from answer_with(run, run.keep(sql, verdict.response)))
