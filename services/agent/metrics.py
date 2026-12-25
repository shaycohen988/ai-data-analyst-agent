"""Counts how requests end, for `GET /metrics`.

The counts live in memory and start at zero with the service. The traces are the durable record.
"""

from typing import Literal

from fastapi import Response
from prometheus_client import CollectorRegistry, Counter, disable_created_metrics, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_PLAIN_0_0_4

from contracts.agent import AskRequest, Failure

Outcome = Literal["answered", "declined", "failed", "cancelled"]

disable_created_metrics()  # Otherwise every count comes with a second line for its start time.


class Metrics:
    def __init__(self):
        self.registry = CollectorRegistry()  # Its own, so that two apps never share counts.
        self.requests = Counter(
            "agent_requests",  # The library adds `_total`.
            "Finished requests, by how they ended. Cancelled means that the user left before.",
            ["system", "mode", "outcome", "failure"],
            registry=self.registry,
        )

    def record(self, request: AskRequest, outcome: Outcome, failure: Failure | None = None) -> None:
        labels = {"system": request.system, "mode": request.mode, "outcome": outcome}
        self.requests.labels(**labels, failure=failure or "").inc()

    def page(self) -> Response:
        return Response(generate_latest(self.registry), media_type=CONTENT_TYPE_PLAIN_0_0_4)
