"""What the model is sent. If the model server refuses it, the results are shortened.

Only the conversation changes: claims, charts and the answer still use the full results.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from contracts.agent import QueryResult
from services.agent import prompts
from services.agent.clients import PromptRefused, Reply
from services.agent.run import Run

Call = tuple[str, str]  # The name of a tool and its arguments.


@dataclass
class Shown:
    """A result that has not been shortened, and the message that holds it."""

    result: QueryResult
    message: dict
    call: Call | None


class Conversation:
    def __init__(self, run: Run, tools: list[dict]):
        self.run = run
        self.tools = tools
        self.messages: list[dict] = []
        self.calls: set[Call] = set()  # Making one of these again would be a loop.
        self.shown: list[Shown] = []

    def add(
        self, messages: list[dict], results: Iterable[QueryResult] = (), call: Call | None = None
    ) -> None:
        """The last message holds the `results`, and `call` is what the model asked for."""
        self.messages += messages
        self.shown += [Shown(result, messages[-1], call) for result in results]
        if call:
            self.calls.add(call)

    def ask(self) -> Reply:
        try:
            return self.run.ask_model(self.messages, self.tools)
        except PromptRefused:
            shortened = self._shorten()
            if not shortened:
                raise
        self.run.trace.write("shortened", queries=shortened)
        return self.run.ask_model(self.messages, self.tools)

    def _shorten(self) -> list[str]:
        """Leaves the first rows of every result, for good. Returns the ids of the results."""
        shortened = []
        for shown in self.shown:
            full = prompts.show_result(shown.result)
            short = prompts.show_result(shown.result, shortened=True)
            before = shown.message["content"]
            # The last match, because the question comes first and may quote a result.
            after = short.join(before.rsplit(full, 1))
            if len(after) < len(before):
                shown.message["content"] = after
                self.calls.discard(shown.call)  # The model may ask for the full result again.
                shortened.append(shown.result.id)
        self.shown = []  # Nothing more can be won from any of them.
        return shortened
