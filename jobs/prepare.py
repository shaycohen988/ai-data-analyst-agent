"""Prepares a dataset: copies its SQLite files into warehouse.db, lets the model describe them, and
builds index.db for search.

python -m jobs.prepare sample
python -m jobs.prepare bird
python -m jobs.prepare bird --without financial    # makes its questions unanswerable
python -m jobs.prepare mydata

It can run as often as you like. It does only what has changed since the last time.

`sample` is generated. Every other dataset is a folder, and only the databases are required:

    data/<dataset>/input/sources/<source>.sqlite              or .sqlite3 or .db
    data/<dataset>/input/descriptions/<source>/<table>.csv    what the columns mean
    data/<dataset>/input/definitions.json                     what the business terms mean

What nobody has described, the model does. Its text is kept in one file that can be corrected:

    data/<dataset>/generated/descriptions.json

MODEL_URL and the other MODEL_ settings say which model. Without them, it is one on this computer.
"""

import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

from jobs.describe import Model, describe, read_texts
from jobs.index import build_index
from jobs.warehouse import build_warehouse
from sample import shop
from services.retrieval import embed

ROOT = Path(__file__).resolve().parent.parent
SUFFIXES = {".sqlite", ".sqlite3", ".db"}
# When this code changes, files that an older version built are built again.
WAREHOUSE_CODE = [ROOT / "jobs" / "warehouse.py"]
INDEX_CODE = [
    ROOT / "jobs" / "index.py",
    ROOT / "jobs" / "facts.py",
    ROOT / "jobs" / "describe.py",
    ROOT / "services" / "retrieval" / "embed.py",
    ROOT / "services" / "retrieval" / "model_files.py",
    ROOT / "services" / "retrieval" / "text.py",
]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dataset", help="sample, or the name of a folder in data/")
    parser.add_argument("--input", type=Path, help="default: data/<dataset>/input")
    parser.add_argument("--warehouse", type=Path, help="default: data/<dataset>/warehouse.db")
    parser.add_argument("--index", type=Path, help="default: data/<dataset>/index.db")
    parser.add_argument(
        "--texts", type=Path, help="default: data/<dataset>/generated/descriptions.json"
    )
    parser.add_argument("--without", nargs="*", default=[], metavar="SOURCE")
    parser.add_argument("--no-model", action="store_true", help="add no descriptions")
    args = parser.parse_args()

    home = ROOT / "data" / args.dataset
    warehouse = args.warehouse or home / "warehouse.db"
    index = args.index or home / "index.db"
    if args.dataset == "sample":
        originals = [Path(shop.__file__)]  # The code that generates shop.sqlite.
        descriptions, definitions, texts_file = shop.DESCRIPTIONS, shop.DEFINITIONS, shop.TEXTS
    else:
        inputs = args.input or home / "input"
        folder = inputs / "sources"
        originals = sorted(path for path in folder.glob("*") if path.suffix.lower() in SUFFIXES)
        if not originals:
            bird = " Run: python -m jobs.download_bird" if args.dataset == "bird" else ""
            parser.error(f"No {', '.join(sorted(SUFFIXES))} files in {folder}.{bird}")
        descriptions, definitions = inputs / "descriptions", inputs / "definitions.json"
        texts_file = args.texts or home / "generated" / "descriptions.json"
    originals = [path for path in originals if path.stem not in args.without]

    started = time.perf_counter()
    for path in (warehouse, index):
        path.parent.mkdir(parents=True, exist_ok=True)
    found = _built_from(index)
    warehouse_id = _identify_warehouse(originals)
    new_warehouse = not warehouse.exists() or found.get("warehouse") != warehouse_id
    with tempfile.TemporaryDirectory() as temporary:
        sources: list[Path] = []
        if new_warehouse:
            sources = _open(args.dataset, originals, Path(temporary))
            build_warehouse(sources, warehouse)

        if args.no_model:
            texts = read_texts(texts_file)
        else:
            texts = describe(warehouse, descriptions, texts_file, Model.from_environment())

        index_id = _identify_index(warehouse_id, descriptions, definitions, texts)
        if not new_warehouse and found.get("index") == index_id:
            print(f"Nothing has changed in {args.dataset}.")
            return
        sources = sources or _open(args.dataset, originals, Path(temporary))
        # Written last, so a run that stops halfway is noticed and repeated.
        built_from = {"warehouse": warehouse_id, "index": index_id}
        embedder = embed.load()
        build_index(
            warehouse, sources, descriptions, definitions, texts, index, built_from, embedder
        )
    size = warehouse.stat().st_size / 1e6, index.stat().st_size / 1e6
    print(
        f"Prepared {args.dataset} from {len(sources)} source(s) in "
        f"{time.perf_counter() - started:.0f} s: warehouse {size[0]:.1f} MB"
        f"{'' if new_warehouse else ' (not changed)'}, index {size[1]:.1f} MB"
    )


def _identify_warehouse(originals: list[Path]) -> str:
    """Changes whenever the warehouse has to be built again."""
    made_from = hashlib.sha256()
    for path in originals:
        for file in (path, _log_of(path)):
            if file.exists():
                # Reading gigabytes at every start would be slow. Size and time are enough.
                stat = file.stat()
                made_from.update(f"{file.name} {stat.st_size} {stat.st_mtime_ns}\n".encode())
    for path in WAREHOUSE_CODE:
        made_from.update(path.read_bytes())
    return made_from.hexdigest()


def _identify_index(
    warehouse_id: str, descriptions: Path, definitions: Path, texts: dict[str, Any]
) -> str:
    """Changes whenever the index has to be built again."""
    made_from = hashlib.sha256(warehouse_id.encode())
    for path in [*sorted(descriptions.rglob("*.csv")), definitions]:
        if path.exists():
            made_from.update(f"{path.relative_to(definitions.parent).as_posix()}\n".encode())
            made_from.update(path.read_bytes())
    made_from.update(json.dumps(texts, sort_keys=True).encode())
    for path in INDEX_CODE:
        made_from.update(path.read_bytes())
    return made_from.hexdigest()


def _built_from(index: Path) -> dict[str, str]:
    """The ids stored in an index, or nothing if it is missing, old or damaged."""
    if not index.exists():
        return {}
    db = sqlite3.connect(f"{index.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return dict(db.execute("SELECT part, id FROM built_from"))
    except sqlite3.Error:
        return {}
    finally:
        db.close()


def _open(dataset: str, originals: list[Path], temporary: Path) -> list[Path]:
    if dataset == "sample":
        return [shop.create(temporary / "shop.sqlite")]
    return [_readable(path, temporary) for path in originals]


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
    try:
        main()
    except PermissionError as error:  # On Windows, a file that is open cannot be replaced.
        name = Path(error.filename2 or error.filename).name
        raise SystemExit(
            f"{name} is in use. Close the program that has it open. {error}"
        ) from error
