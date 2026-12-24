"""Three ways to answer the same request, so that they can be compared fairly."""

from collections.abc import Callable

from contracts.agent import System
from services.agent.run import Run, Solution
from services.agent.systems import agent, pipeline, single

SYSTEMS: dict[System, Callable[[Run], Solution]] = {
    "single": single.solve,
    "pipeline": pipeline.solve,
    "agent": agent.solve,
}
