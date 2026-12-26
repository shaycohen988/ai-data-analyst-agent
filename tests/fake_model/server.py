"""A chat API that replies from a script, so that everything around the model can be tested.

    uvicorn --factory tests.fake_model.server:demo --port 8080

`demo` plays fixed replies for the example questions of the sample shop. It checks the page and
the containers. It says nothing about how well a real model does.
"""

import json
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

# Text, a tool name with its arguments, or the status of a refusal.
Reply = str | tuple[str, dict] | int


def create_app(reply: Callable[[dict], Reply]) -> FastAPI:
    app = FastAPI(title="Scripted model")

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        answer = reply(body)
        if isinstance(answer, int):
            error = {"code": answer, "message": "refused by the script", "type": "scripted"}
            return JSONResponse({"error": error}, status_code=answer)
        message = {"role": "assistant", "content": answer if isinstance(answer, str) else None}
        if not isinstance(answer, str):
            name, arguments = answer
            sent = arguments if isinstance(arguments, str) else json.dumps(arguments)
            function = {"name": name, "arguments": sent}
            message["tool_calls"] = [{"id": "x", "type": "function", "function": function}]
        return {
            "id": "scripted",
            "object": "chat.completion",
            "created": 0,
            "model": "scripted",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }

    return app


CITY = "SELECT count(*) AS customers FROM customers WHERE status = 'A' AND city = '{}'"
RETURNS = """SELECT {} AS {}, count(DISTINCT o.order_id) AS orders,
  round(100.0 * count(DISTINCT r.order_id) / count(DISTINCT o.order_id), 1) AS return_rate
FROM orders o {} LEFT JOIN returns r ON r.order_id = o.order_id
WHERE o.status = 'D' GROUP BY 1 ORDER BY {}"""
BAND = "CASE WHEN delivery_days <= 3 THEN '1-3 days' WHEN delivery_days <= 6 THEN '4-6 days' "
BAND += "ELSE '7 or more days' END"
ITEMS = "JOIN order_items i USING (order_id) JOIN products p USING (product_id)"

DEMO: dict[str, list[Reply]] = {
    "How many active customers live in Munich?": [
        ("run_query", {"sql": CITY.format("Munich")}),
        ("find_values", {"text": "Munich", "table": "customers", "column": "city"}),
        ("submit", {"sql": CITY.format("München")}),
    ],
    "What is the revenue per product category?": [
        (
            "submit",
            {
                "sql": "SELECT p.category, round(sum(i.quantity * i.unit_price), 2) AS revenue\n"
                "FROM order_items i JOIN orders o USING (order_id) JOIN products p "
                "USING (product_id)\nWHERE o.status = 'D' GROUP BY p.category ORDER BY revenue DESC"
            },
        ),
    ],
    "Which employees took sick leave last month?": [
        ("find_tables", {"query": "employee sick leave absence"}),
        ("decline", {"reason": "The shop database holds nothing about employees or leave."}),
    ],
    "What separates orders that are returned: product category, or delivery time?": [
        (
            "make_plan",
            {
                "steps": [
                    "Compare the return rate by product category",
                    "Compare the return rate by delivery time",
                    "Decide which one separates returned orders more clearly",
                ]
            },
        ),
        ("run_query", {"sql": RETURNS.format("p.category", "category", ITEMS, "3 DESC")}),
        ("run_query", {"sql": RETURNS.format(BAND, "delivery_time", "", "1")}),
        (
            "make_chart",
            {
                "query": "q2",
                "type": "bar",
                "x": "delivery_time",
                "y": "return_rate",
                "title": "Return rate (%) by delivery time",
            },
        ),
    ],
}


def demo() -> FastAPI:
    def reply(body: dict) -> Reply:
        messages = body["messages"]
        asked = next(m["content"] for m in messages if m["role"] == "user")
        turn = sum(m["role"] == "assistant" for m in messages)
        for question, script in DEMO.items():
            if question in asked and body.get("tools"):
                return script[turn] if turn < len(script) else _finish(messages)
        if "tools" in body:
            return "decline", {"reason": "This scripted model only knows the example questions."}
        value = asked.strip().splitlines()[-1]
        if "Munich" in asked:
            return f"{value} active customers live in Munich."
        return "Revenue differs between the product categories."

    return create_app(reply)


def _finish(messages: list[dict]) -> Reply:
    """Reads the numbers from the results, as a real model has to."""
    tables = [m["content"] for m in messages if m["content"] and m["content"].startswith("Result")]
    rows = [[line.split(" | ") for line in table.splitlines()[2:]] for table in tables]
    category, delivery = rows
    claims = [
        {
            "text": f"By category, the return rate lies between {category[-1][2]}% "
            f"({category[-1][0]}) and {category[0][2]}% ({category[0][0]}).",
            "query": "q1",
        },
        {
            "text": f"It rises from {delivery[0][2]}% for {delivery[0][0]} to "
            f"{delivery[-1][2]}% for {delivery[-1][0]}.",
            "query": "q2",
        },
    ]
    conclusion = "Delivery time separates returned orders more clearly than product category does. "
    conclusion += "This is a link, not proof of a cause."
    return "finish", {"answer": "Delivery time", "conclusion": conclusion, "claims": claims}
