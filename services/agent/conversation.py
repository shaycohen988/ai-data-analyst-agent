"""What the model is sent, kept within its context window by showing less of the results.

The agent shortens the results of old steps. The report of the pipeline holds all results in one
message, so there they share the room. Only these conversations change: claims, charts and the
answer still use the full results.
"""

import json
from dataclasses import dataclass, field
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
    tools: list[dict] = field(default_factory=list)  # Part of the prompt too. Only the opening.
    tokens: float = field(init=False)  # An estimate until the model server has counted it.
    counted: bool = False
    call: Call | None = None
    shows: Shown | None = None
    text: str = ""  # How the last message starts, which is where it shows that.
    outdated: bool = False  # The model no longer sees the result, so it may ask once more.

    def __post_init__(self) -> None:
        self.tokens = self.estimate()

    def estimate(self) -> int:
        return estimate([*self.messages, *self.tools])

    def rewrite(self, content: str, density: float = 1) -> None:
        """Replaces the last message by a shorter one."""
        self.messages[-1]["content"] = content
        self.tokens = min(self.tokens, self.estimate() * density)
        self.counted = False

    def shorten(self, rows: int = prompts.KEPT_ROWS) -> bool:
        """Keeps this many rows of a query, or the names of the tables. False if nothing is won."""
        text = _show(self.shows, rows)
        if len(text) >= len(self.text):
            return False
        self.rewrite(text + self.messages[-1]["content"].removeprefix(self.text))
        self.text = text
        self.outdated = True
        return True


class Conversation:
    """Knows how large the prompt is. The kinds of conversation below know what can be shortened."""

    def __init__(self, run: Run, system: str, first: str, tools: list[dict]):
        self.run = run
        self.tools = tools
        self.parts = [Part(prompts.messages(system, first), tools)]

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
        self.parts.append(Part(messages, call=call, shows=shows, text=text))

    def ask(self) -> Reply:
        self._fit()
        reply = self.run.ask_model(self.messages, self.tools)
        self._count(reply.usage.prompt_tokens)
        return reply

    def _fit(self) -> None:
        model = self.run.clients.model
        limit, before = model.prompt_limit, self.tokens
        if before <= limit:
            return
        queries, tables = self._shorten(limit)
        # A prompt that is still too long is sent anyway. Only the server knows its exact size.
        if queries or tables:
            self.run.trace.write(
                "shortened",
                queries=queries,
                tables=tables,
                tokens_before=round(before),
                tokens_after=round(self.tokens),
            )

    def _shorten(self, limit: int) -> tuple[list[str], list[str]]:
        """Returns the queries and the tables of which the model sees less now."""
        raise NotImplementedError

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


class Steps(Conversation):
    """The agent's conversation. The opening and the last step stay whole."""

    def repeats(self, call: Call) -> bool:
        """Whether this is a loop. A call may be made once more after its result was shortened."""
        earlier = [part for part in self.parts if part.call == call]
        return len(earlier) > 1 or any(not part.outdated for part in earlier)

    def _shorten(self, limit: int) -> tuple[list[str], list[str]]:
        target = min(TARGET * self.run.clients.model.context_tokens, limit)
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
        return [part.shows.id for part in queries], tables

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


class Report(Conversation):
    """All results of the pipeline in one message. Without old steps, they share the room."""

    def __init__(self, run: Run, tools: list[dict]):
        self.texts = {id_: prompts.show_result(result) for id_, result in run.queries.items()}
        first = prompts.report(run.request.question, self.texts.values())
        super().__init__(run, prompts.REPORTER, first, tools)

    def _shorten(self, limit: int) -> tuple[list[str], list[str]]:
        opening, question = self.parts[0], self.run.request.question
        # More than 1 if the server has counted this message, and it was larger than estimated.
        density = max(opening.tokens / opening.estimate(), 1)
        others = self.tokens - opening.tokens
        empty = prompts.messages(prompts.REPORTER, prompts.report(question, []))
        room = limit / density - others - estimate([*empty, *self.tools])
        texts = share(self.run.queries, room)
        opening.rewrite(prompts.report(question, texts.values()), density)
        changed = [id_ for id_, text in texts.items() if text != self.texts[id_]]
        self.texts = texts
        return changed, []


def share(results: dict[str, QueryResult], room: float) -> dict[str, str]:
    """Gives every result an equal share of the room, and shows the rows that fit.

    The result that takes the least gets the next row. So all grow evenly, and what small results
    leave over goes to the larger ones. None is left out, even if no row fits.
    """
    longer = {id_: _ways_to_show(result) for id_, result in results.items()}
    shown = {id_: texts.pop(0) for id_, texts in longer.items()}
    room -= sum(map(_size, shown.values()))
    while growing := [id_ for id_, texts in longer.items() if texts]:
        smallest = min(growing, key=lambda id_: _size(shown[id_]))
        text = longer[smallest].pop(0)
        extra = _size(text) - _size(shown[smallest])
        if extra <= room:
            shown[smallest] = text
            room -= extra
        else:
            longer[smallest] = []  # Its next row does not fit, so it stays as it is.
    return shown


def _ways_to_show(result: QueryResult) -> list[str]:
    """Without rows, with one more each time, and in full. Leaves out what saves nothing."""
    full = prompts.show_result(result)
    rows = range(min(len(result.rows), prompts.MAX_ROWS))
    fewer = [prompts.show_result(result, shortened_to=kept) for kept in rows]
    return [*(text for text in fewer if len(text) < len(full)), full]


def _size(text: str) -> int:
    return estimate(text + "\n\n")


def estimate(content: Any) -> int:
    """One token per 2 characters is on the safe side: wide results measured 2.1, schemas 3.1.

    It counts bytes, because other alphabets need more tokens per character.
    """
    return len(json.dumps(content, ensure_ascii=False).encode()) // 2 + 1


def _show(item: Shown, shortened_to: int | None = None) -> str:
    if isinstance(item, QueryResult):
        return prompts.show_result(item, shortened_to)
    return prompts.knowledge(item, shortened=shortened_to is not None)
