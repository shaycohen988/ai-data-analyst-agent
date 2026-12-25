"""What the agent's model is sent, kept within its context window by shortening old results.

Only this conversation changes. Claims, charts and the answer still use the full results.
"""

import json
from dataclasses import dataclass
from typing import Any

from contracts.agent import QueryResult
from contracts.retrieval import SearchResponse
from services.agent import prompts
from services.agent.clients import Reply
from services.agent.run import Run

# Shortening goes on until the prompt fills only this share of the window. Freeing a lot at once
# matters, because llama.cpp reads everything after the first change again.
TARGET = 0.6

Call = tuple[str, str]  # The name of a tool and its arguments.
Shown = QueryResult | SearchResponse  # What can also be shown in fewer words.


@dataclass(eq=False)
class Part:
    """Messages that were added together: the opening, or one step."""

    messages: list[dict]
    tokens: float  # An estimate until the model server has counted it.
    counted: bool = False
    call: Call | None = None
    shows: Shown | None = None
    text: str = ""  # How the last message starts, which is where it shows that.
    outdated: bool = False  # The model no longer sees the result, so it may ask once more.

    def shorten(self, rows: int = prompts.KEPT_ROWS) -> bool:
        """Keeps this many rows of a query, or the names of the tables. False if nothing is won."""
        text = _show(self.shows, rows)
        if len(text) >= len(self.text):
            return False
        last = self.messages[-1]
        last["content"] = text + last["content"].removeprefix(self.text)
        self.text = text
        self.tokens = min(self.tokens, estimate(self.messages))
        self.counted = False
        self.outdated = True
        return True


class Conversation:
    def __init__(self, run: Run, system: str, first: str, tools: list[dict]):
        self.run = run
        self.tools = tools
        opening = prompts.messages(system, first)
        self.parts = [Part(opening, estimate([opening, tools]))]

    @property
    def messages(self) -> list[dict]:
        return [message for part in self.parts for message in part.messages]

    @property
    def tokens(self) -> float:
        return sum(part.tokens for part in self.parts)

    def add(
        self, messages: list[dict], call: Call | None = None, shows: Shown | None = None
    ) -> None:
        """Adds one step. Without a `call`, making the same call again is not a loop."""
        text = _show(shows) if shows else ""
        self.parts.append(Part(messages, estimate(messages), call=call, shows=shows, text=text))

    def repeats(self, call: Call) -> bool:
        """Whether this is a loop. A call may be made once more after its result was shortened."""
        earlier = [part for part in self.parts if part.call == call]
        return len(earlier) > 1 or any(not part.outdated for part in earlier)

    def ask(self) -> Reply:
        self._fit()
        reply = self.run.ask_model(self.messages, self.tools)
        self._count(reply.usage.prompt_tokens)
        return reply

    def _fit(self) -> None:
        """Shortens old results if needed. The opening and the last step stay whole."""
        model = self.run.clients.model
        limit, before = model.prompt_limit, self.tokens
        if before <= limit:
            return
        target = min(TARGET * model.context_tokens, limit)
        queries = self._shorten_old(QueryResult, target)
        # A small model may invent column names when a schema disappears, so schemas go only if the
        # prompt still does not fit.
        tables = []
        if self.tokens > limit:
            found = self._shorten_old(SearchResponse, target)
            tables = [table.name for part in found for table in part.shows.tables]
            self._hide(tables)
        if self.tokens > limit and self._cut_newest(limit, limit - target):
            queries.append(self.parts[-1])

        # A prompt that is still too long is sent anyway. Only the server knows its exact size.
        if queries or tables:
            self.run.trace.write(
                "shortened",
                queries=[part.shows.id for part in queries],
                tables=tables,
                tokens_before=round(before),
                tokens_after=round(self.tokens),
            )

    def _shorten_old(self, kind: type[Shown], target: float) -> list[Part]:
        """Starts with the oldest, and stops at the target. Returns what is shorter now."""
        shortened = []
        for part in self.parts[1:-1]:
            if self.tokens <= target:
                break
            if isinstance(part.shows, kind) and part.shorten():
                shortened.append(part)
        return shortened

    def _hide(self, tables: list[str]) -> None:
        """Lets `find_tables` show these tables again, even for a search that was made before."""
        if tables:
            self.run.hidden |= set(tables)
            for part in self.parts:
                if part.call and part.call[0] == "find_tables":
                    part.outdated = True

    def _cut_newest(self, limit: int, least: float) -> bool:
        """Keeps the rows that fit, if the newest result is too big by itself."""
        newest = self.parts[-1]
        if not isinstance(newest.shows, QueryResult):
            return False
        rest = self.tokens - newest.tokens
        # If the rest alone seems too long, cutting this result cannot help, and the estimate may be
        # wrong. So it may still take as much room as shortening is meant to free.
        room = limit - rest if rest < limit else least
        for rows in reversed(range(min(len(newest.shows.rows), prompts.MAX_ROWS))):
            if newest.tokens <= room:
                break
            newest.shorten(rows)
        return newest.outdated

    def _count(self, exact: int) -> None:
        """Corrects the estimates, so that all parts together have the size the server reported.

        Knowing the size of each part tells how much room is won when it is shortened.
        """
        estimated = [part for part in self.parts if not part.counted]
        if not exact or not estimated:
            return
        rest = max(exact - sum(part.tokens for part in self.parts if part.counted), 0)
        scale = rest / sum(part.tokens for part in estimated)
        for part in estimated:
            part.tokens *= scale
            part.counted = True


def estimate(content: Any) -> int:
    """One token per 2 characters is on the safe side: wide results measured 2.1, schemas 3.1.

    It counts bytes, because other alphabets need more tokens per character.
    """
    return len(json.dumps(content, ensure_ascii=False).encode()) // 2 + 1


def _show(item: Shown, shortened_to: int | None = None) -> str:
    if isinstance(item, QueryResult):
        return prompts.show_result(item, shortened_to)
    return prompts.knowledge(item, shortened=shortened_to is not None)
