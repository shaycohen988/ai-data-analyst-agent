"""Builds warehouse.db and index.db from any SQLite files.

python -m jobs.build sample
python -m jobs.build bird
python -m jobs.build bird --without financial    # makes its questions unanswerable
python -m jobs.build mydata

`sample` is generated. Every other dataset is a folder, and only the databases are required:

    data/<dataset>/input/sources/<source>.sqlite              or .sqlite3 or .db
    data/<dataset>/input/descriptions/<source>/<table>.csv    what the columns mean
    data/<dataset>/input/definitions.json                     what the business terms mean
"""

import argparse
import shutil
import tempfile
import time
from pathlib import Path

from jobs.index import build_index
from jobs.warehouse import build_warehouse
from sample import shop

ROOT = Path(__file__).resolve().parent.parent
SUFFIXES = {".sqlite", ".sqlite3", ".db"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dataset", help="sample, or the name of a folder in data/")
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
            folder = inputs / "sources"
            sources = sorted(path for path in folder.glob("*") if path.suffix.lower() in SUFFIXES)
            if not sources:
                bird = " Run: python -m jobs.download_bird" if args.dataset == "bird" else ""
                parser.error(f"No {', '.join(sorted(SUFFIXES))} files in {folder}.{bird}")
            sources = [_readable(source, Path(temporary)) for source in sources]
            descriptions, definitions = inputs / "descriptions", inputs / "definitions.json"
        sources = [source for source in sources if source.stem not in args.without]
        build_warehouse(sources, warehouse)
        build_index(warehouse, sources, descriptions, definitions, index)
    size = warehouse.stat().st_size / 1e6, index.stat().st_size / 1e6
    print(
        f"Built {args.dataset} from {len(sources)} source(s) in "
        f"{time.perf_counter() - started:.0f} s: warehouse {size[0]:.1f} MB, index {size[1]:.1f} MB"
    )


def _readable(source: Path, temporary: Path) -> Path:
    """A copy, if the database is in WAL mode. Otherwise the file itself.

    SQLite has to write next to a WAL database to open it, and the input folder is read-only. The
    latest changes may also still be in the `-wal` file, so that is copied too.
    """
    with source.open("rb") as file:
        if file.read(19)[18:] != b"\x02":  # Byte 18 of the file header: 1 is normal, 2 is WAL.
            return source
    log = source.with_name(source.name + "-wal")
    if log.exists():
        shutil.copyfile(log, temporary / log.name)
    return Path(shutil.copyfile(source, temporary / source.name))


if __name__ == "__main__":
    main()
