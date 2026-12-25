"""Sends benchmark questions to the agent service and records the answers.

    python -m evals.run dev --system agent --name agent-9b
    python -m evals.run dev --system agent --name consistency --repeat 5 --temperature 0.7

A run can be stopped and started again: questions that already have an answer are skipped.
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx2

from contracts.agent import Answer, AskRequest, Info, Settings
from contracts.retrieval import Definition, SearchResponse
from evals import dataset
from evals.search import needed_tables
from services.retrieval import embed
from services.retrieval.index import Index

RUNS = Path(__file__).resolve().parent.parent / "runs"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("split", choices=["dev", "test"])
    parser.add_argument("--system", choices=["single", "pipeline", "agent"], required=True)
    parser.add_argument("--name", required=True, help="the results go to runs/<name>.jsonl")
    parser.add_argument(
        "--context",
        choices=["search", "no-definitions", "perfect"],
        default="search",
        help="perfect: give the needed tables and the right definition instead of searching",
    )
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--temperature", type=float, default=0)
    parser.add_argument(
        "--every", type=int, default=1, help="2 takes every second question, from every database"
    )
    parser.add_argument("--limit", type=int, help="only the first questions, for a quick look")
    parser.add_argument("--url", default="http://127.0.0.1:8300")
    args = parser.parse_args()

    questions = dataset.load(args.split)[:: args.every][: args.limit]
    # A model answer can take minutes. The service sets the limits, not this client.
    client = httpx2.Client(base_url=args.url, timeout=None)
    info = Info.model_validate(client.get("/info").raise_for_status().json())
    if info.dataset != "bird":
        sys.exit(f"The service runs on the {info.dataset!r} data. Start it with DATASET=bird.")

    RUNS.mkdir(exist_ok=True)
    output = RUNS / f"{args.name}.jsonl"
    settings_file = RUNS / f"{args.name}.settings.json"
    options = {key: value for key, value in vars(args).items() if key not in ("limit", "url")}
    settings = {
        **options,
        **info.model_dump(),
        "questions": dataset.checksum(),
        "commit": _git("rev-parse", "--short", "HEAD"),
        "uncommitted_changes": bool(_git("status", "--porcelain")),
    }
    if settings_file.exists() and json.loads(settings_file.read_text("utf-8")) != settings:
        sys.exit(f"{settings_file} has other settings. Choose a new --name.")
    settings_file.write_text(json.dumps(settings, indent=1), "utf-8")

    done = set()
    if output.exists():
        records = [json.loads(line) for line in output.read_text("utf-8").splitlines()]
        done = {(record["id"], record["attempt"]) for record in records}
    todo = [
        (question, attempt)
        for attempt in range(args.repeat)
        for question in questions
        if (question.id, attempt) not in done
    ]
    index = Index(dataset.INDEX, embed.load()) if args.context == "perfect" else None
    started = time.perf_counter()
    with output.open("a", encoding="utf-8") as file:
        for number, (question, attempt) in enumerate(todo, start=1):
            request = AskRequest(
                question=question.text,
                system=args.system,
                source="evaluation",
                settings=Settings(
                    temperature=args.temperature,
                    **({"definitions": 0} if args.context == "no-definitions" else {}),
                    context=_perfect_context(index, question) if index else None,
                    write_text=False,  # Only the query is graded.
                ),
            )
            answer = ask(client, request)
            if answer.failure in ("model_unavailable", "search_unavailable", "sql_unavailable"):
                sys.exit(f"Stopped at question {question.id}: {answer.text} Run again to resume.")
            record = {
                "id": question.id,
                "attempt": attempt,
                "sql": answer.queries[0].sql if answer.queries else None,
                **answer.model_dump(include={"status", "failure", "trace_id", "invalid_calls"}),
                "usage": answer.usage.model_dump(),
                "elapsed_ms": answer.elapsed_ms,
            }
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
            file.flush()
            pace = (time.perf_counter() - started) / number
            print(f"{number}/{len(todo)} {question.id} {answer.status}, {pace:.0f} s each")
    print(f"Next: python -m evals.grade {output.relative_to(RUNS.parent).as_posix()}")


def ask(client: httpx2.Client, request: AskRequest) -> Answer:
    """Reads the event stream to its end and returns the answer."""
    final = None
    with client.stream("POST", "/ask", json=request.model_dump()) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if line.startswith("data: "):
                event = json.loads(line.removeprefix("data: "))
                if event["type"] == "answer":
                    final = Answer.model_validate(event["answer"])
    if final is None:
        raise RuntimeError("The stream ended without an answer")
    return final


def _perfect_context(index: Index, question: dataset.Question) -> SearchResponse:
    return SearchResponse(
        tables=index.tables(needed_tables(question.sql)),
        definitions=[Definition(id=0, text=question.definition)] if question.definition else [],
    )


def _git(*arguments: str) -> str:
    return subprocess.run(["git", *arguments], capture_output=True, text=True).stdout.strip()


if __name__ == "__main__":
    main()
