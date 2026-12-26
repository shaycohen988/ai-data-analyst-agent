"""Compares graded runs.

python -m evals.report runs/single.graded.jsonl runs/agent.graded.jsonl
"""

import argparse
import json
import statistics
from itertools import combinations
from pathlib import Path

from evals.statistics import interval, mcnemar


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", type=Path, nargs="+")
    paths = parser.parse_args().runs
    print(render({p.name.removesuffix(".graded.jsonl"): _read(p) for p in paths}))


def _read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def render(runs: dict[str, list[dict]]) -> str:
    lines = [
        "| Run | Questions | Correct | 95% interval | Wrong | No answer | Median s | p95 s "
        "| Model calls | Tokens | Invalid calls |",
        "|" + " --- |" * 11,
    ]
    for name, records in runs.items():
        total = len(records)
        count = {o: sum(r["outcome"] == o for r in records) for o in ("correct", "wrong")}
        low, high = interval(count["correct"], total)
        seconds = sorted(record["elapsed_ms"] / 1000 for record in records)
        usage = [record["usage"] for record in records]
        tokens = statistics.mean(u["prompt_tokens"] + u["completion_tokens"] for u in usage)
        lines.append(
            f"| {name} | {total} | {count['correct'] / total:.1%} | {low:.0%} to {high:.0%} "
            f"| {count['wrong'] / total:.1%} "
            f"| {(total - count['correct'] - count['wrong']) / total:.1%} "
            f"| {statistics.median(seconds):.1f} | {seconds[int(0.95 * (total - 1))]:.1f} "
            f"| {statistics.mean(u['model_calls'] for u in usage):.1f} | {tokens:,.0f} "
            f"| {sum(record['invalid_calls'] for record in records)} |"
        )

    if len(runs) > 1:
        correct = {
            name: {record["id"]: record["outcome"] == "correct" for record in records}
            for name, records in runs.items()
        }
        lines += ["", "| Comparison | Only first right | Only second right | p |"]
        lines.append("|" + " --- |" * 4)
        for (first, a), (second, b) in combinations(correct.items(), 2):
            shared = a.keys() & b.keys()
            only_a = sum(a[id_] and not b[id_] for id_ in shared)
            only_b = sum(b[id_] and not a[id_] for id_ in shared)
            verdict = mcnemar(only_a, only_b)
            note = "" if verdict < 0.05 else " (inconclusive)"
            lines.append(f"| {first} vs {second} | {only_a} | {only_b} | {verdict:.3f}{note} |")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
