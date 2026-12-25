"""Counts how requests end and what they cost, for `GET /metrics`.

The counts live in memory and start at zero with the service. The traces are the durable record.
"""

from typing import Literal

from fastapi import Response
from prometheus_client import (
    CollectorRegistry,
    Counter,
    Histogram,
    disable_created_metrics,
    generate_latest,
)
from prometheus_client.exposition import CONTENT_TYPE_PLAIN_0_0_4

from contracts.agent import AskRequest, Failure, Usage

Outcome = Literal["answered", "declined", "failed", "cancelled"]
# In seconds. The defaults of the library end at 10, where a simple question on a laptop begins.
BUCKETS = [1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 300, 600]

disable_created_metrics()  # Otherwise every count comes with a second line for its start time.


class Metrics:
    def __init__(self):
        self.registry = CollectorRegistry()  # Its own, so that two apps never share counts.
        self.requests = Counter(
            "agent_requests",  # The library adds `_total`.
            "Finished requests, by how they ended. Cancelled means that the user left before.",
            ["source", "system", "mode", "outcome", "failure"],
            registry=self.registry,
        )
        self.seconds = Histogram(
            "agent_request_seconds",
            "Time of the whole run. Leaves out the wait for an earlier request.",
            ["source", "system", "mode", "outcome"],
            registry=self.registry,
            buckets=BUCKETS,
        )
        self.tokens = Counter(
            "agent_tokens",
            "Tokens that the model server reported, also for runs that ended early.",
            ["source", "system", "mode", "kind"],
            registry=self.registry,
        )

    def record(
        self,
        request: AskRequest,
        outcome: Outcome,
        *,
        elapsed_ms: float,
        usage: Usage,
        failure: Failure | None = None,
    ) -> None:
        labels = {"source": request.source, "system": request.system, "mode": request.mode}
        self.requests.labels(**labels, outcome=outcome, failure=failure or "").inc()
        self.seconds.labels(**labels, outcome=outcome).observe(elapsed_ms / 1000)
        self.tokens.labels(**labels, kind="prompt").inc(usage.prompt_tokens)
        self.tokens.labels(**labels, kind="completion").inc(usage.completion_tokens)

    def page(self) -> Response:
        return Response(generate_latest(self.registry), media_type=CONTENT_TYPE_PLAIN_0_0_4)
