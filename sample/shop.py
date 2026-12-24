"""A small online shop, invented for this project and generated the same way every time.

It contains the three problems the agent is built for:
- values stored unlike people write them: Munich is `München`, Germany is `DE`
- business terms that the schema does not explain: "active customer", "revenue"
- a pattern to investigate: returns depend on delivery time, not on product category
"""

import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DESCRIPTIONS = HERE / "descriptions"
DEFINITIONS = HERE / "definitions.json"

SCHEMA = """
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    country TEXT NOT NULL,
    signup_date DATE NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE products (
    product_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price REAL NOT NULL
);
CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers (customer_id),
    order_date DATE NOT NULL,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    delivery_days INTEGER
);
CREATE TABLE order_items (
    order_id INTEGER NOT NULL REFERENCES orders (order_id),
    product_id INTEGER NOT NULL REFERENCES products (product_id),
    quantity INTEGER NOT NULL,
    unit_price REAL NOT NULL,
    PRIMARY KEY (order_id, product_id)
);
CREATE TABLE returns (
    return_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders (order_id),
    return_date DATE NOT NULL,
    reason TEXT NOT NULL
);
"""

CITIES = {
    "DE": ["München", "Köln", "Berlin", "Hamburg"],
    "FR": ["Paris", "Lyon", "Marseille"],
    "IT": ["Roma", "Milano", "Torino"],
    "ES": ["Madrid", "Sevilla"],
    "NL": ["Amsterdam", "Den Haag"],
}
FIRST = [
    "Anna",
    "Ben",
    "Clara",
    "David",
    "Elif",
    "Felix",
    "Greta",
    "Hugo",
    "Ines",
    "Jonas",
    "Katja",
    "Liam",
    "Mara",
    "Nico",
    "Olga",
]
LAST = [
    "Adler",
    "Bianchi",
    "Costa",
    "Dubois",
    "Ernst",
    "Fischer",
    "Garcia",
    "Hansen",
    "Ivanova",
    "Jansen",
    "Keller",
]
PRODUCTS = {
    "Kitchen": ["Kettle", "Toaster", "Blender", "Pan", "Knife set", "Scale"],
    "Garden": ["Hose", "Rake", "Planter", "Lantern", "Gloves"],
    "Office": ["Desk lamp", "Chair", "Notebook", "Monitor stand", "Pen set"],
    "Sport": ["Yoga mat", "Dumbbell", "Jump rope", "Bottle"],
}


def create(target: Path) -> Path:
    rng = random.Random(7)
    db = sqlite3.connect(target)
    db.executescript(SCHEMA)

    customers = []
    for number in range(1, 301):
        country = rng.choices(list(CITIES), weights=[5, 3, 2, 2, 1])[0]
        signup = date(2024, 1, 1) + timedelta(days=rng.randrange(500))
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        status = rng.choices(["A", "P", "C"], weights=[7, 2, 1])[0]
        customers.append((number, name, rng.choice(CITIES[country]), country, signup, status))
    _insert(db, "customers", [(*c[:4], c[4].isoformat(), c[5]) for c in customers])

    products = [
        (number, name, category, round(rng.uniform(8, 120), 2))
        for number, (category, name) in enumerate(
            ((category, name) for category, names in PRODUCTS.items() for name in names), start=1
        )
    ]
    _insert(db, "products", products)

    orders, items, returns = [], [], []
    for number in range(1, 2001):
        customer = rng.choice(customers)
        ordered = customer[4] + timedelta(days=rng.randrange(365))
        status = rng.choices(["D", "S", "X"], weights=[88, 7, 5])[0]
        days = rng.choices(range(1, 13), weights=[6, 14, 16, 13, 10, 8, 7, 6, 5, 4, 3, 2])[0]
        channel = rng.choice(["web", "app", "phone"])
        delivered = status == "D"
        orders.append(
            (number, customer[0], ordered.isoformat(), channel, status, days if delivered else None)
        )
        for product in rng.sample(products, rng.choice([1, 1, 2, 3])):
            items.append((number, product[0], rng.choice([1, 1, 1, 2, 3]), product[3]))
        chance = 0.04 if days <= 3 else 0.10 if days <= 6 else 0.28
        if delivered and rng.random() < chance:
            returned = ordered + timedelta(days=days + rng.randrange(1, 15))
            reason = rng.choices(["LATE", "DMG", "MIND"], weights=[days, 3, 3])[0]
            returns.append((len(returns) + 1, number, returned.isoformat(), reason))
    _insert(db, "orders", orders)
    _insert(db, "order_items", items)
    _insert(db, "returns", returns)
    db.commit()
    db.close()
    return target


def _insert(db: sqlite3.Connection, table: str, rows: list[tuple]) -> None:
    marks = ", ".join("?" * len(rows[0]))
    db.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
