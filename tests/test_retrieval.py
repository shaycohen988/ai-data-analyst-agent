from contracts.retrieval import ValueMatch


def test_finds_tables_and_follows_foreign_keys(index):
    found = index.search("Which product category sells best?", tables=1)
    assert [(t.name, t.linked) for t in found.tables] == [
        ("products", False),
        ("order_items", True),
    ]


def test_schema_text_explains_codes(index):
    customers = next(t for t in index.search("customers").tables if t.name == "customers")
    assert "A is active, P is paused, C is closed" in customers.schema_text
    assert "FOREIGN KEY (customer_id)" not in customers.schema_text


def test_finds_the_business_definition(index):
    found = index.search("How many active customers are there?")
    assert found.definitions[0].text == "active customer refers to customers.status = 'A'"


def test_question_without_known_words_finds_nothing(index):
    assert index.search("what is the").tables == []


def test_value_lookup_forgives_spelling(index):
    munich = ValueMatch(table="customers", column="city", value="München")
    for text in ("Munich", "munchen", "MÜNCHEN"):
        found = index.values(text, "customers", "city")
        assert found.matches[0] == munich
        assert not found.exact
    assert index.values("München", "customers", "city").exact


def test_value_lookup_lists_a_short_column_when_nothing_is_similar(index):
    found = index.values("delivered", "orders", "status")
    assert {match.value for match in found.matches} == {"D", "S", "X"}


def test_unknown_column_is_reported(index):
    assert not index.values("x", "orders", "delivery_days").indexed
