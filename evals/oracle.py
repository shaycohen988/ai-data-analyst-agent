"""A stand-in for the model that already knows every reference query.

    python -m evals.oracle        # serves on port 8390
    MODEL_URL=http://host.docker.internal:8390/v1 DATASET=bird docker compose up -d
    python -m evals.run dev --system agent --name oracle

It must score 100%. Anything less means that the services, the runner or the grader lose correct
answers, and every real score would be too low. It is not a result.
"""

import uvicorn

from evals.dataset import load
from tests.fake_model.server import Reply, create_app

ANSWERS = {question.text: question.sql for split in ("dev", "test") for question in load(split)}


def reply(body: dict) -> Reply:
    asked = next(m["content"] for m in body["messages"] if m["role"] == "user")
    sql = ANSWERS[asked.rpartition("\nQuestion: ")[2]]
    return ("submit", {"sql": sql}) if body.get("tools") else f"```sql\n{sql}\n```"


if __name__ == "__main__":
    # Docker Desktop reaches programs on 127.0.0.1, so nothing is opened to the network.
    uvicorn.run(create_app(reply), host="127.0.0.1", port=8390, log_level="warning")
