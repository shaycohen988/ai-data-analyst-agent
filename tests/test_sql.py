"""The SQL service must be safe when it is called directly, whatever the caller does."""

import pytest
from starlette.testclient import TestClient

from services.sql.api import create_app


@pytest.mark.parametrize(
    ("sql", "kind"),
    [
        ("DELETE FROM orders", "not_select"),
        ("EXPLAIN DELETE FROM orders", "not_select"),  # SQLite itself compiles this one.
        ("ATTACH 'other.db' AS other", "not_select"),
        ("PRAGMA table_info(orders)", "not_select"),
        ("SELECT 1; DROP TABLE orders", "not_select"),
        ("-- nothing", "not_select"),
        ("SELECT * FROM sqlite_master", "forbidden"),
        ("SELECT count(*) FROM sqlite_master", "forbidden"),
        ("SELECT * FROM pragma_table_info('orders')", "forbidden"),
        ("SELECT load_extension('evil')", "forbidden"),
        ("SELECT zeroblob(1000000000)", "runtime"),
        ("SELECT missing FROM orders", "invalid"),
        ("SELECT FROM WHERE", "invalid"),
        (
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT max(i) FROM n",
            "timeout",
        ),
    ],
)
def test_refuses(warehouse, sql, kind):
    response = warehouse.run(sql)
    assert response.error.kind == kind
    assert response.rows == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FROM orders;",
        "WITH t AS (SELECT 1 AS a) SELECT count(*) FROM t",
        "SELECT status FROM orders UNION SELECT status FROM customers",
        "SELECT 'DELETE FROM orders'",
    ],
)
def test_accepts(warehouse, sql):
    assert warehouse.run(sql).error is None


def test_misspelled_column_in_double_quotes_is_an_error(warehouse):
    # SQLite's default reads "statuss" as text, and the query silently finds nothing.
    response = warehouse.run("""SELECT count(*) FROM orders WHERE "statuss" = 'D'""")
    assert response.error.kind == "invalid"
    assert response.error.suggestion == "Similar columns: orders.status."


def test_suggests_the_table_that_has_the_column(warehouse):
    response = warehouse.run("SELECT category FROM orders")
    assert response.error.suggestion == "category is a column of: products."


def test_reports_text_filters_with_their_real_table(warehouse):
    response = warehouse.run(
        "SELECT 1 FROM orders o JOIN customers c USING (customer_id) "
        "WHERE o.status IN ('D', 'S') AND 'Berlin' = CITY AND o.channel <> 'web'"
    )
    found = [(f.table, f.column, f.value) for f in response.filters]
    assert sorted(found) == [
        ("customers", "city", "Berlin"),
        ("orders", "status", "D"),
        ("orders", "status", "S"),
    ]


def test_cuts_long_results(warehouse):
    client = TestClient(create_app(warehouse))
    body = client.post("/run", json={"sql": "SELECT order_id FROM orders", "max_rows": 5}).json()
    assert len(body["rows"]) == 5
    assert body["truncated"]
    assert client.post("/run", json={"sql": "SELECT 1", "max_rows": 5000}).status_code == 422
