"""The actions that the model can choose from.

Each tool is a Pydantic model for its arguments plus a function. The same model produces the JSON
schema that the model server sees and validates what the model sends back.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from contracts.agent import Answer, Claim, Mode
from services.agent import answer, charts, gate, prompts
from services.agent.clients import SearchUnavailable, ToolCall
from services.agent.conversation import Shown
from services.agent.run import Run


@dataclass
class Outcome:
    text: str
    ok: bool = True
    answer: Answer | None = None  # Set when the tool ends the run.
    may_repeat: bool = False  # The same call can succeed next time, so it is not a loop.
    # What the text starts with, so that the conversation can show less of it later.
    shows: Shown | None = None


class FindTables(BaseModel):
    query: str = Field(min_length=1, max_length=300, description="Words to look for")


class FindValues(BaseModel):
    text: str = Field(min_length=1, max_length=200, description="The value as people write it")
    table: str = Field(default="", description="Search only this table")
    column: str = Field(default="", description="Search only this column")


class RunQuery(BaseModel):
    sql: str = Field(min_length=1, max_length=20_000, description="One SQLite SELECT query")


class Submit(RunQuery):
    pass


class Decline(BaseModel):
    reason: str = Field(min_length=1, max_length=500, description="What is missing, for the user")


class MakePlan(BaseModel):
    steps: list[str] = Field(min_length=1, max_length=8, description="Short steps, in order")


class MakeChart(BaseModel):
    query: str = Field(description="The result to draw, such as q2")
    type: Literal["bar", "line", "scatter"]
    x: str = Field(description="Column for the categories, dates or first number")
    y: str = Field(description="Column with the numbers to compare")
    title: str = Field(min_length=1, max_length=120)


class Finish(BaseModel):
    answer: str = Field(min_length=1, max_length=200, description="The answer in a few words")
    conclusion: str = Field(min_length=1, max_length=1_000, description="Two or three sentences")
    claims: list[Claim] = Field(min_length=1, max_length=8)


def find_tables(run: Run, args: FindTables) -> Outcome:
    try:
        found = run.search(args.query, tables=3, definitions=3)
    except SearchUnavailable:
        return Outcome("Search is unavailable. Continue without it.", ok=False, may_repeat=True)
    new = run.remember(found)
    if not new.tables and not new.definitions:
        everything = run.tables.keys() - run.hidden >= set(found.all_tables)
        shown = "The whole database" if everything else "What comes closest"
        return Outcome(
            f"Nothing new. {shown} is already shown above. To look for a name or another value, "
            "use find_values. If the question needs data that is not there, call decline."
        )
    return Outcome(prompts.knowledge(new), shows=new)


def find_values(run: Run, args: FindValues) -> Outcome:
    try:
        found = run.values(args.text, args.table, args.column)
    except SearchUnavailable:
        return Outcome("Search is unavailable. Continue without it.", ok=False, may_repeat=True)
    if not found.indexed:
        return Outcome("That column does not exist or is not indexed. Use run_query.", ok=False)
    if not found.matches:
        return Outcome("No similar value is stored.")
    lines = [f"{match.table}.{match.column} = '{match.value}'" for match in found.matches]
    return Outcome("Closest stored values:\n" + "\n".join(lines))


def run_query(run: Run, args: RunQuery) -> Outcome:
    response = run.sql(args.sql)
    if response.error:
        return Outcome(f"Error: {gate.explain(response.error)}", ok=False)
    result = run.keep(args.sql, response)
    text = prompts.show_result(result)
    # In a question, submit makes this check. The queries of an investigation are never submitted.
    if run.request.mode == "investigation" and (missing := gate.missing_values(run, response)):
        text += f"\n\nCheck this first: {' '.join(missing)}"
    return Outcome(text, shows=result)


def submit(run: Run, args: Submit) -> Outcome:
    verdict = gate.check(run, args.sql)
    if verdict.rejection:
        return Outcome(f"Rejected: {verdict.rejection}", ok=False)
    new = {kind: text for kind, text in verdict.warnings.items() if kind not in run.warned}
    if new:
        run.warned |= new.keys()
        text = f"Check this first: {' '.join(new.values())} Submit again if the query is right."
        return Outcome(text, ok=False, may_repeat=True)
    result = run.keep(args.sql, verdict.response)
    chart = charts.pick(result)
    return Outcome(
        "Accepted.",
        answer=run.answered(
            answer.describe(run, result), queries=[result], charts=[chart] if chart else []
        ),
    )


def decline(run: Run, args: Decline) -> Outcome:
    return Outcome("Declined.", answer=run.declined(args.reason))


def make_plan(run: Run, args: MakePlan) -> Outcome:
    return Outcome("\n".join(f"{n}. {step}" for n, step in enumerate(args.steps, start=1)))


def make_chart(run: Run, args: MakeChart) -> Outcome:
    result = run.queries.get(args.query)
    if result is None:
        return Outcome(f"There is no result {args.query}. {_known_results(run)}", ok=False)
    if problem := charts.problem(result, args.type, args.x, args.y):
        return Outcome(problem, ok=False)
    run.charts.append(charts.build(result, args.type, args.x, args.y, args.title))
    return Outcome("The chart will appear in the answer.")


def finish(run: Run, args: Finish) -> Outcome:
    supported, problems = [], []
    for claim in args.claims:
        problem = _claim_problem(run, claim)
        if problem:
            problems.append(f'"{claim.text}": {problem}')
        else:
            supported.append(claim)
    cited = [run.queries[id_] for id_ in dict.fromkeys(claim.query for claim in supported)]
    summary = f"{args.answer}\n{args.conclusion}"
    if extra := answer.unsupported_numbers(summary, cited, run.request.question):
        problems.append(f"The conclusion uses numbers no claim supports: {', '.join(extra)}.")

    if problems and "claims" not in run.warned:
        run.warned.add("claims")
        text = "Fix these, or they will be removed:\n" + "\n".join(problems)
        return Outcome(text, ok=False, may_repeat=True)
    if not supported:
        return Outcome("No claim is supported.", False, run.failed("no_supported_claims"))
    if extra:
        # The text around an invented number cannot be trusted either. The claims can.
        args.answer, args.conclusion = "", " ".join(claim.text for claim in supported)
    shown = {claim.query for claim in supported} | {chart.query for chart in run.charts}
    return Outcome(
        "Accepted.",
        answer=run.answered(
            args.conclusion,
            short_answer=args.answer,
            claims=supported,
            removed_claims=len(args.claims) - len(supported),
            queries=[result for id_, result in run.queries.items() if id_ in shown],
            charts=run.charts,
        ),
    )


def _claim_problem(run: Run, claim: Claim) -> str | None:
    result = run.queries.get(claim.query)
    if result is None:
        return f"there is no result {claim.query}. {_known_results(run)}"
    if wrong := answer.unsupported_numbers(claim.text, [result], run.request.question):
        return f"{', '.join(wrong)} not found in {claim.query}."
    return None


def _known_results(run: Run) -> str:
    return f"Results so far: {', '.join(run.queries) or 'none'}."


@dataclass(frozen=True)
class Tool:
    description: str
    arguments: type[BaseModel]
    function: Callable[[Run, Any], Outcome]
    modes: tuple[Mode, ...] = ("question", "investigation")


TOOLS: dict[str, Tool] = {
    "find_tables": Tool(
        "Find which table to use, from words in its name or columns, and business definitions.",
        FindTables,
        find_tables,
    ),
    "find_values": Tool(
        "Find where a text value, such as a person or a city, is stored and how it is spelled.",
        FindValues,
        find_values,
    ),
    "run_query": Tool("Run a query and see the first rows.", RunQuery, run_query),
    "submit": Tool("Give the final query.", Submit, submit, ("question",)),
    "make_plan": Tool("Write or change the plan.", MakePlan, make_plan, ("investigation",)),
    "make_chart": Tool(
        "Add a chart of one result to the answer.", MakeChart, make_chart, ("investigation",)
    ),
    "finish": Tool("Give the conclusion and its claims.", Finish, finish, ("investigation",)),
    "decline": Tool("Say that the database cannot answer the question.", Decline, decline),
}


def names(mode: Mode) -> list[str]:
    return [name for name, tool in TOOLS.items() if mode in tool.modes]


def schemas(allowed: list[str]) -> list[dict]:
    """The tool list in the format of the chat API."""
    return [schema(name, TOOLS[name].description, TOOLS[name].arguments) for name in allowed]


def schema(name: str, description: str, arguments: type[BaseModel]) -> dict:
    parameters = _plain(arguments.model_json_schema())
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


def _plain(node: Any) -> Any:
    """Drops titles, which only cost tokens, and text lengths, which llama.cpp cannot enforce when
    they are large. The length is still checked when the call comes back."""
    if isinstance(node, dict):
        return {
            key: _plain(value)
            for key, value in node.items()
            if key not in ("title", "maxLength", "minLength") or isinstance(value, dict)
        }
    return [_plain(item) for item in node] if isinstance(node, list) else node


def parse(call: ToolCall, allowed: list[str]) -> BaseModel | str:
    """The validated arguments, or what is wrong with the call."""
    if call.name not in allowed:
        return f"There is no tool {call.name!r}. Tools: {', '.join(allowed)}."
    return parse_arguments(call.arguments, TOOLS[call.name].arguments)


def parse_arguments[T: BaseModel](sent: str, model: type[T]) -> T | str:
    try:
        return model.model_validate_json(sent)
    except ValidationError as error:
        return " ".join(
            f"{'.'.join(map(str, item['loc'])) or 'arguments'}: {item['msg']}."
            for item in error.errors()
        )
