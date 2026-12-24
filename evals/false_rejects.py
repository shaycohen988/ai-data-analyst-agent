"""Checks that the SQL service accepts every reference query.

    python -m evals.false_rejects dev

A safety check that blocks good queries would lower every score, so it has to be measured.
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor

from evals.dataset import WAREHOUSE, load
from services.sql.warehouse import Warehouse


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("split", choices=["dev", "test"])
    questions = load(parser.parse_args().split)
    warehouse = Warehouse(WAREHOUSE)
    with ThreadPoolExecutor(4) as pool:
        responses = list(pool.map(lambda question: warehouse.run(question.sql), questions))
    rejected = [(q.id, r.error) for q, r in zip(questions, responses, strict=True) if r.error]
    for id_, error in rejected:
        print(f"{id_}: {error.kind}: {error.message}")
    filters = sum(len(response.filters) for response in responses)
    print(f"{len(rejected)} of {len(questions)} rejected, {filters} text filters found")
    sys.exit(bool(rejected))


if __name__ == "__main__":
    main()
