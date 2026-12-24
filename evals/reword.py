"""Asks the local model to say the benchmark questions in other words.

    python -m evals.reword dev

BIRD's questions often repeat the names of tables and columns, which people who do not know the
database cannot do. The model sees only the question, so it cannot copy names from the schema.

The result is data/bird/reworded.json. Read it before you trust a number that is based on it. If a
question no longer asks the same, correct it or set "wrong" to true, which leaves it out.
"""

import argparse
import json

from pydantic import BaseModel, Field

from evals.dataset import REWORDED, load
from jobs.describe import Model
from services.retrieval.text import STOP_WORDS, words

ENOUGH = 0.5  # At most this share of the ordinary words may stay.

SYSTEM = """\
You rewrite questions. Ask for exactly the same thing, but in the words of somebody who has never \
seen the database. Replace the ordinary nouns, verbs and technical terms with everyday words.

Keep every name of a person, place or thing, every number, date, code and quoted text as it is. \
Keep every condition. Do not add anything and do not answer the question. Write nothing before the \
tool call.

Examples:
- "List the names of products whose price exceeds 100." becomes "Which things that are for sale \
cost more than 100?"
- "What is the average delivery time of orders placed by customers in Berlin?" becomes "How long \
do people in Berlin usually wait until their purchases arrive?\""""


class Reworded(BaseModel):
    """Write the question in other words."""

    question: str = Field(
        description="The same question in other words", json_schema_extra={"maxLength": 300}
    )


def kept(original: str, text: str) -> tuple[list[str], float]:
    """The ordinary words that stayed, and their share. Names and numbers do not count, because
    they have to stay."""
    ordinary = dict.fromkeys(
        word
        for part in original.split()[1:]
        if (word := part.strip(".,?!'\"()")).isalpha() and word.islower()
    )
    ordinary = [word for word in ordinary if word not in STOP_WORDS]
    stayed = [word for word in ordinary if word in words(text).split()]
    return stayed, len(stayed) / len(ordinary) if ordinary else 0.0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("split", choices=["dev", "test"])
    args = parser.parse_args()
    model = Model.from_environment(SYSTEM)
    done = json.loads(REWORDED.read_text("utf-8")) if REWORDED.exists() else {}
    todo = [question for question in load(args.split) if question.id not in done]
    for number, question in enumerate(todo, start=1):
        drafts: dict[str, float] = {}
        request = question.text
        for temperature in (0, 0.5, 0.8):  # At first, the 4B model often repeats the question.
            reply = model.fill(Reworded, request, [], temperatures=(temperature,), max_tokens=150)
            if reply is None:
                continue
            draft = " ".join(reply.question.split())
            stayed, drafts[draft] = kept(question.text, draft)
            if drafts[draft] <= ENOUGH:
                break
            request = f"Do not use the words {', '.join(stayed)} in this one.\n{question.text}"
        if not drafts:
            print(f"{question.id}: no usable reply")
            continue
        text = min(drafts, key=drafts.__getitem__)
        done[question.id] = {"original": question.text, "text": text, "wrong": False}
        REWORDED.write_text(json.dumps(done, ensure_ascii=False, indent=1) + "\n", "utf-8")
        print(f"{number}/{len(todo)} {question.text}\n    {text}", flush=True)


if __name__ == "__main__":
    main()
