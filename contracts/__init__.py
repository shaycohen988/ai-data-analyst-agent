"""API models shared by the services. This is the only code that services have in common."""

from pydantic import BaseModel, ConfigDict

TRACE_HEADER = "X-Trace-Id"


class Message(BaseModel):
    """Refuses unknown fields, so a service that changed its API fails loudly."""

    model_config = ConfigDict(extra="forbid")
