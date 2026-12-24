"""Builds warehouse.db and index.db.

python -m jobs.build sample
python -m jobs.build bird
python -m jobs.build bird --without financial    # makes its questions unanswerable
"""

import argparse
import tempfile
import time
from pathlib import Path

from jobs.index import build_index
from jobs.warehouse import build_warehouse
from sample import shop

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dataset", choices=["sample", "bird"])
    parser.add_argument("--input", type=Path, help="default: data/<dataset>/input")
    parser.add_argument("--warehouse", type=Path, help="default: data/<dataset>/warehouse.db")
    parser.add_argument("--index", type=Path, help="default: data/<dataset>/index.db")
    parser.add_argument("--without", nargs="*", default=[], metavar="SOURCE")
    parser.add_argument("--if-missing", action="store_true", help="skip if both files exist")
    args = parser.parse_args()

    home = ROOT / "data" / args.dataset
    warehouse = args.warehouse or home / "warehouse.db"
    index = args.index or home / "index.db"
    if args.if_missing and warehouse.exists() and index.exists():
        print("Already built.")
        return
    for path in (warehouse, index):
        path.parent.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as temporary:
        if args.dataset == "sample":
            sources = [shop.create(Path(temporary) / "shop.sqlite")]
            descriptions, definitions = shop.DESCRIPTIONS, shop.DEFINITIONS
        else:
            inputs = args.input or home / "input"
            sources = sorted((inputs / "sources").glob("*.sqlite"))
            if not sources:
                parser.error(f"No databases in {inputs}. Run: python -m jobs.download_bird")
            descriptions, definitions = inputs / "descriptions", inputs / "definitions.json"
        sources = [source for source in sources if source.stem not in args.without]
        build_warehouse(sources, warehouse)
        build_index(warehouse, sources, descriptions, definitions, index)
    size = warehouse.stat().st_size / 1e6, index.stat().st_size / 1e6
    print(
        f"Built {args.dataset} from {len(sources)} source(s) in "
        f"{time.perf_counter() - started:.0f} s: warehouse {size[0]:.1f} MB, index {size[1]:.1f} MB"
    )


if __name__ == "__main__":
    main()
