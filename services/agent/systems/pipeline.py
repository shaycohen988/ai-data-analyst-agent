"""System B: the same steps in the same order, whatever the question.

It gets the same feedback as the agent, but code decides when. For an investigation, the model
writes every query up front and cannot change the plan.
"""

import time
from collections.abc import Generator

from pydantic import BaseModel, Field

from contracts.agent import QueryResult, Step
from services.agent import gate, prompts, tools
from services.agent.clients import Reply
from services.agent.conversation import Conversation
from services.agent.run import Run, Solution
from services.agent.systems.common import answer_with, extract_sql, first_search

MAX_REPAIRS = 2


def solve(run: Run) -> Solution:
    if run.request.mode == "investigation":
        return (yield from _investigate(run))
    found = yield from first_search(run)

    started = time.perf_counter()
    messages = prompts.messages(prompts.WRITER, prompts.question(run.request.question, found))
    sql = extract_sql(run.ask_model(messages).text)
    yield run.step("write_sql", sql or "No query.", by="model", started=started, ok=bool(sql))
    result = yield from _check_and_repair(run, sql, messages)
    if result is None:
        return run.failed("query_rejected")
    return (yield from answer_with(run, result))


def _check_and_repair(
    run: Run, sql: str, messages: list[dict]
) -> Generator[Step, None, QueryResult | None]:
    messages = list(messages)
    for repairs_left in range(MAX_REPAIRS, -1, -1):
        if not sql:
            return None
        started = time.perf_counter()
        verdict = gate.check(run, sql)
        yield run.step(
            "gate",
            verdict.problems or "Passed.",
            by="code",
            started=started,
            ok=not verdict.problems,
        )
        if not verdict.problems or not repairs_left:
            break

        started = time.perf_counter()
        messages += [
            {"role": "assistant", "content": f"```sql\n{sql}\n```"},
            {
                "role": "user",
                "content": f"Problem: {verdict.problems}\n"
                "Reply with the corrected query. If the query is right, repeat it.",
            },
        ]
        repaired = extract_sql(run.ask_model(messages).text)
        yield run.step(
            "repair_sql", repaired or "No query.", by="model", started=started, ok=bool(repaired)
        )
        if repaired == sql:
            break  # The model stands by its query. Asking again would change nothing.
        sql = repaired
    return None if verdict.rejection else run.keep(sql, verdict.response)


class PlannedQuery(BaseModel):
    purpose: str = Field(max_length=200)
    sql: str = Field(min_length=1, max_length=20_000)


class WriteQueries(BaseModel):
    queries: list[PlannedQuery] = Field(min_length=1, max_length=8)


def _investigate(run: Run) -> Solution:
    found = yield from first_search(run)
    question = prompts.question(run.request.question, found)

    started = time.perf_counter()
    write_queries = tools.schema(
        "write_queries", "Give all the queries that the analysis needs.", WriteQueries
    )
    messages = prompts.messages(prompts.PLANNER, question)
    reply = run.ask_model(messages, [write_queries])
    plan = _arguments(run, reply, "write_queries", WriteQueries)
    if isinstance(plan, str):
        yield run.step("write_queries", plan, by="model", started=started, ok=False)
        return run.failed("query_rejected")
    listed = "\n".join(f"{n}. {query.purpose}" for n, query in enumerate(plan.queries, start=1))
    yield run.step("write_queries", listed, by="model", started=started)

    for query in plan.queries:
        repair = prompts.messages(prompts.WRITER, f"{question}\nThis query: {query.purpose}")
        yield from _check_and_repair(run, query.sql, repair)
    if not run.queries:
        return run.failed("query_rejected")

    results = run.queries.values()
    report = Conversation(run, tools.schemas(["finish"]))
    report.add(prompts.report(run.request.question, results), results)
    for _ in range(2):  # Unsupported claims go back to the model once, as they do for the agent.
        started = time.perf_counter()
        conclusion = _arguments(run, report.ask(), "finish", tools.Finish)
        if isinstance(conclusion, str):
            outcome = tools.Outcome(conclusion, ok=False)
        else:
            outcome = tools.finish(run, conclusion)
        yield run.step("finish", outcome.text, by="model", started=started, ok=outcome.ok)
        if outcome.answer:
            return outcome.answer
        report.add([{"role": "user", "content": outcome.text}])
    return run.failed("no_supported_claims")


def _arguments[T: BaseModel](run: Run, reply: Reply, name: str, model: type[T]) -> T | str:
    """The arguments of the one tool that was asked for, or what is wrong with the reply."""
    call = reply.call
    if call is None or call.name != name:
        problem = f"Reply with a call to {name}."
    else:
        problem = tools.parse_arguments(call.arguments, model)
    if isinstance(problem, str):
        run.invalid_calls += 1
    return problem
