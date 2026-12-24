"""Measures how fast the model server is, and whether its tool calls can be used.

    python -m evals.model_check --url http://127.0.0.1:8080/v1

Uses the real prompts, tools and search results of the first dev questions. This is a check of the
model server, not a result: it does not look at whether the SQL is right.
"""

import argparse
import statistics
import time

import httpx2

from evals import dataset
from services.agent import prompts, tools
from services.agent.clients import ToolCall
from services.retrieval import embed
from services.retrieval.index import Index


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--calls", type=int, default=20)
    parser.add_argument("--seconds", type=float, default=60, help="stop after this time")
    args = parser.parse_args()

    client = httpx2.Client(timeout=300)
    index = Index(dataset.INDEX, embed.load())
    allowed = tools.names("question")
    questions = dataset.load("dev")
    # Spread over the dev databases, whose schemas differ a lot in size.
    questions = questions[:: max(1, len(questions) // args.calls)][: args.calls]
    valid, records, started = 0, [], time.perf_counter()
    for question in questions:
        if time.perf_counter() - started > args.seconds:
            break
        found = index.search(question.text)
        body = {
            "model": "local",
            "messages": prompts.messages(prompts.AGENT, prompts.question(question.text, found)),
            "tools": tools.schemas(allowed),
            "tool_choice": "required",
            "temperature": 0,
            "max_tokens": 2048,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        sent = time.perf_counter()
        response = client.post(f"{args.url}/chat/completions", json=body)
        response.raise_for_status()
        data = response.json()
        calls = data["choices"][0]["message"].get("tool_calls") or []
        problem = "no tool call"
        if calls:
            function = calls[0]["function"]
            parsed = tools.parse(ToolCall(function["name"], function["arguments"]), allowed)
            problem = parsed if isinstance(parsed, str) else ""
        valid += not problem
        records.append(data["timings"] | {"seconds": time.perf_counter() - sent})
        name = calls[0]["function"]["name"] if calls else "-"
        print(
            f"{question.id}: {name}, {records[-1]['seconds']:.1f} s, "
            f"{data['usage']['prompt_tokens']} tokens in, "
            f"{data['usage']['completion_tokens']} out {problem}"
        )

    def middle(key: str) -> float:
        return statistics.median(record[key] for record in records)

    print(f"\nValid tool calls: {valid} of {len(records)}")
    print(f"Reading: {middle('prompt_per_second'):.0f} tokens/s")
    print(f"Writing: {middle('predicted_per_second'):.1f} tokens/s")
    print(f"First step of a question: median {middle('seconds'):.1f} s")


if __name__ == "__main__":
    main()
