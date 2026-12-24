import pytest

from contracts.agent import QueryResult
from services.agent import charts
from services.agent.answer import fixed_text, unsupported_numbers


def result(columns, rows, **options):
    return QueryResult(id="q1", sql="SELECT 1", columns=columns, rows=rows, **options)


@pytest.mark.parametrize(
    ("columns", "rows", "expected"),
    [
        (["n"], [[13]], "number"),
        (["name"], [["Ann"]], None),
        (["region", "share"], [["a", 1.5], ["b", 2]], "bar"),
        (["share", "region"], [[1.5, "a"], [2, "b"]], "bar"),
        (["customer_id", "orders"], [[1, 5], [2, 7]], "bar"),
        (["month", "orders"], [["2024-01", 5], ["2024-02", 7]], "line"),
        (["year", "orders"], [[2023, 5], [2024, 7]], "line"),
        (["price", "sold"], [[1.5, 5], [2.5, 7]], "scatter"),
        (["paid", "sold"], [[1.5, 5], [2.5, 7]], "scatter"),  # Ends in "id", but is no id.
        (["region", "share"], [["a", 1]], None),
        (["region", "share"], [["a", 1], ["a", 2]], None),
        (["region", "share"], [[str(n), n] for n in range(21)], None),
        (["a", "b", "c"], [["a", 1, 2], ["b", 3, 4]], None),
        (["region", "share"], [], None),
    ],
)
def test_shape_decides_the_chart(columns, rows, expected):
    chart = charts.pick(result(columns, rows))
    assert (chart.type if chart else None) == expected


def test_cut_off_result_gets_no_chart():
    rows = [["a", 1], ["b", 2]]
    assert charts.pick(result(["region", "share"], rows, truncated=True)) is None


def test_chart_holds_the_real_rows_in_order():
    chart = charts.pick(result(["region", "share.%"], [["b", 2], ["a", None], ["c", 1]]))
    assert chart.spec["data"]["values"] == [{"x": "b", "y": 2}, {"x": "c", "y": 1}]
    assert chart.spec["encoding"]["x"]["title"] == "share.%"


@pytest.mark.parametrize(
    ("text", "unsupported"),
    [
        ("There are 1,234 orders.", []),
        ("The share is 11.3%.", []),  # 0.1128 as a percentage
        ("The change is 5.5.", []),  # -5.5
        ("In 1994 it was high.", []),  # from the date
        ("Of 3 groups, one leads.", []),  # the number of rows
        ("Top 10 customers.", []),  # from the question
        ("The value in q9 and A3 is high.", []),  # names, not numbers
        ("The share is 11.4%.", ["11.4"]),
        ("There are 1,235 orders.", ["1,235"]),
    ],
)
def test_numbers_must_come_from_the_result(text, unsupported):
    rows = [[1234, "1994-05-01"], [0.1128, "x"], [-5.5, None]]
    assert unsupported_numbers(text, [result(["a", "b"], rows)], "Top 10?") == unsupported


def test_fixed_text():
    assert fixed_text(result(["n"], [[1234.5]])) == "The answer is 1,234.5."
    assert fixed_text(result(["n"], [])) == "The query returned no rows."
    assert fixed_text(result(["n"], [[1], [2]])) == "The query returned 2 rows."
