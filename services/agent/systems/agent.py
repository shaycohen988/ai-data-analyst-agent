"""System C: the model picks each step, and code decides what is allowed."""

import json
import time

from pydantic import BaseModel

from services.agent import prompts, tools
from services.agent.clients import ToolCall
from services.agent.conversation import Conversation
from services.agent.run import Run, Solution
from services.agent.systems.common import first_search

MAX_STEPS = {"question": 8, "investigation": 20}


def solve(run: Run) -> Solution:
    found = yield from first_search(run)
    mode = run.request.mode
    system = prompts.AGENT if mode == "question" else prompts.INVESTIGATOR
    first = prompts.question(run.request.question, found, can_search=True)
    allowed = tools.names(mode)
    conversation = Conversation(run, tools.schemas(allowed))
    conversation.add(prompts.messages(system, first))
    warned_about_repeating = False

    for steps_left in range(MAX_STEPS[mode] - 1, -1, -1):
        repeat_key = None  # Set if making the same call again would be a loop.
        started = time.perf_counter()
        reply = conversation.ask()
        call = reply.call or ToolCall("none", "{}")
        arguments = (
            tools.parse(call, allowed) if reply.call else "Every reply must call one of the tools."
        )

        if isinstance(arguments, str):
            run.invalid_calls += 1
            outcome = tools.Outcome(f"Invalid call. {arguments}", ok=False)
        elif (key := (call.name, arguments.model_dump_json())) in conversation.calls:
            if warned_about_repeating:
                outcome = tools.Outcome("Repeated again.", ok=False)
                yield _record(run, call, arguments, outcome, started)
                return run.failed("repeated_call")
            warned_about_repeating = True
            outcome = tools.Outcome(
                "You already made this exact call, and the result is above. Do something else.",
                ok=False,
            )
        else:
            outcome = tools.TOOLS[call.name].function(run, arguments)
            repeat_key = None if outcome.may_repeat else key

        yield _record(run, call, arguments, outcome, started)
        if outcome.answer:
            return outcome.answer
        number = len(conversation.messages)
        exchange = _exchange(number, reply.text, reply.call, outcome.text, steps_left)
        conversation.add(exchange, outcome.results, call=repeat_key)
    return run.failed("step_limit")


def _record(
    run: Run, call: ToolCall, arguments: BaseModel | str, outcome: tools.Outcome, started: float
):
    shown = {"sent": call.arguments} if isinstance(arguments, str) else arguments.model_dump()
    return run.step(
        call.name, outcome.text, by="model", arguments=shown, started=started, ok=outcome.ok
    )


def _exchange(
    number: int, text: str, call: ToolCall | None, result: str, steps_left: int
) -> list[dict]:
    """The call and its result, as the model will see them in the conversation."""
    if steps_left <= 2:
        result += f"\n\nSteps left: {steps_left}. Finish now."
    if call is None:
        return [{"role": "assistant", "content": text}, {"role": "user", "content": result}]
    id_ = f"call_{number}"
    # Some servers parse old arguments again and fail if they are not valid JSON.
    arguments = call.arguments if _is_json_object(call.arguments) else "{}"
    function = {"name": call.name, "arguments": arguments}
    return [
        {
            "role": "assistant",
            "content": text,
            "tool_calls": [{"id": id_, "type": "function", "function": function}],
        },
        {"role": "tool", "tool_call_id": id_, "content": result},
    ]


def _is_json_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except json.JSONDecodeError:
        return False
