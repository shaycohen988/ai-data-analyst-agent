"""Prepares a dataset: copies its SQLite files into warehouse.db, and builds index.db for search.

python -m jobs.prepare sample
python -m jobs.prepare bird
python -m jobs.prepare bird --without financial    # makes its questions unanswerable
python -m jobs.prepare mydata

It can run as often as you like. It does only what has changed since the last time.

`sample` is generated. Every other dataset is a folder, and only the databases are required:

    data/<dataset>/input/sources/<source>.sqlite              or .sqlite3 or .db
    data/<dataset>/input/descriptions/<source>/<table>.csv    what the columns mean
    data/<dataset>/input/definitions.json                     what the business terms mean
"""

import argparse
import hashlib
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

from jobs.index import build_index
from jobs.warehouse import build_warehouse
from sample import shop

ROOT = Path(__file__).resolve().parent.parent
SUFFIXES = {".sqlite", ".sqlite3", ".db"}
# When this code changes, files that an older version built are built again.
WAREHOUSE_CODE = [ROOT / "jobs" / "warehouse.py"]
INDEX_CODE = [ROOT / "jobs" / "index.py", ROOT / "services" / "retrieval" / "text.py"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dataset", help="sample, or the name of a folder in data/")
    parser.add_argument("--input", type=Path, help="default: data/<dataset>/input")
    parser.add_argument("--warehouse", type=Path, help="default: data/<dataset>/warehouse.db")
    parser.add_argument("--index", type=Path, help="default: data/<dataset>/index.db")
    parser.add_argument("--without", nargs="*", default=[], metavar="SOURCE")
    args = parser.parse_args()

    home = ROOT / "data" / args.dataset
    warehouse = args.warehouse or home / "warehouse.db"
    index = args.index or home / "index.db"
    if args.dataset == "sample":
        originals = [Path(shop.__file__)]  # The code that generates shop.sqlite.
        descriptions, definitions = shop.DESCRIPTIONS, shop.DEFINITIONS
    else:
        inputs = args.input or home / "input"
        folder = inputs / "sources"
        originals = sorted(path for path in folder.glob("*") if path.suffix.lower() in SUFFIXES)
        if not originals:
            bird = " Run: python -m jobs.download_bird" if args.dataset == "bird" else ""
            parser.error(f"No {', '.join(sorted(SUFFIXES))} files in {folder}.{bird}")
        descriptions, definitions = inputs / "descriptions", inputs / "definitions.json"
    originals = [path for path in originals if path.stem not in args.without]

    wanted = _fingerprints(originals, descriptions, definitions)
    found = _built_from(index)
    new_warehouse = not warehouse.exists() or found.get("warehouse") != wanted["warehouse"]
    if not new_warehouse and found == wanted:
        print(f"Nothing has changed in {args.dataset}.")
        return

    for path in (warehouse, index):
        path.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as temporary:
        if args.dataset == "sample":
            sources = [shop.create(Path(temporary) / "shop.sqlite")]
        else:
            sources = [_readable(path, Path(temporary)) for path in originals]
        if new_warehouse:
            build_warehouse(sources, warehouse)
        # Written last, so a run that stops halfway is noticed and repeated.
        build_index(warehouse, sources, descriptions, definitions, index, wanted)
    size = warehouse.stat().st_size / 1e6, index.stat().st_size / 1e6
    print(
        f"Prepared {args.dataset} from {len(sources)} source(s) in "
        f"{time.perf_counter() - started:.0f} s: warehouse {size[0]:.1f} MB"
        f"{'' if new_warehouse else ' (not changed)'}, index {size[1]:.1f} MB"
    )


def _fingerprints(originals: list[Path], descriptions: Path, definitions: Path) -> dict[str, str]:
    """Identifies everything that the two files are made from."""
    warehouse = hashlib.sha256()
    for path in originals:
        for file in (path, _log_of(path)):
            if file.exists():
                # Reading gigabytes at every start would be slow. Size and time are enough.
                stat = file.stat()
                warehouse.update(f"{file.name} {stat.st_size} {stat.st_mtime_ns}\n".encode())
    for path in WAREHOUSE_CODE:
        warehouse.update(path.read_bytes())

    index = hashlib.sha256(warehouse.digest())
    for path in [*sorted(descriptions.rglob("*.csv")), definitions]:
        if path.exists():
            index.update(f"{path.relative_to(definitions.parent).as_posix()}\n".encode())
            index.update(path.read_bytes())
    for path in INDEX_CODE:
        index.update(path.read_bytes())
    return {"warehouse": warehouse.hexdigest(), "index": index.hexdigest()}


def _built_from(index: Path) -> dict[str, str]:
    """The fingerprints stored in an index, or nothing if it is missing, old or damaged."""
    if not index.exists():
        return {}
    db = sqlite3.connect(f"{index.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return dict(db.execute("SELECT part, fingerprint FROM built_from"))
    except sqlite3.Error:
        return {}
    finally:
        db.close()


def _readable(source: Path, temporary: Path) -> Path:
    """A copy, if the database is in WAL mode. Otherwise the file itself.

    SQLite has to write next to a WAL database to open it, and the input folder is read-only. The
    latest changes may also still be in the `-wal` file, so that is copied too.
    """
    with source.open("rb") as file:
        if file.read(19)[18:] != b"\x02":  # Byte 18 of the file header: 1 is normal, 2 is WAL.
            return source
    log = _log_of(source)
    if log.exists():
        shutil.copyfile(log, temporary / log.name)
    return Path(shutil.copyfile(source, temporary / source.name))


def _log_of(source: Path) -> Path:
    return source.with_name(source.name + "-wal")


if __name__ == "__main__":
    main()
