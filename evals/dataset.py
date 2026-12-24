"""The benchmark questions, and how they are split.

The split is by source database, so nothing learned on the dev databases can leak into the test
result.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

HOME = Path(__file__).resolve().parent.parent / "data" / "bird"
WAREHOUSE = HOME / "warehouse.db"
INDEX = HOME / "index.db"
QUESTIONS = HOME / "questions.json"
REWORDED = HOME / "reworded.json"

DEV_SOURCES = {"superhero", "student_club", "financial", "california_schools"}
# These two reference queries do not finish within 60 seconds, so no answer can be graded.
EXCLUDED = {"518", "701"}

Split = Literal["dev", "test"]


@dataclass(frozen=True)
class Question:
    id: str
    source: str
    text: str
    definition: str
    sql: str


def load(split: Split) -> list[Question]:
    questions = [
        Question(
            id=str(item["question_id"]),
            source=item["db_id"],
            text=item["question"],
            definition=(item["evidence"] or "").strip(),
            sql=item["SQL"],
        )
        for item in json.loads(QUESTIONS.read_text("utf-8"))
    ]
    return [
        question
        for question in questions
        if question.id not in EXCLUDED and (question.source in DEV_SOURCES) == (split == "dev")
    ]


def checksum() -> str:
    return hashlib.sha256(QUESTIONS.read_bytes()).hexdigest()[:12]
