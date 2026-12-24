"""Downloads the BIRD databases and the corrected questions into data/bird (about 350 MB).

The data is licensed CC BY-SA 4.0 and is never committed to this repository.
"""

import json
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

import httpx2

from jobs.index import table_names

DATABASES = "https://bird-bench.oss-cn-beijing.aliyuncs.com/dev.zip"
# Corrected questions and column descriptions, pinned to one commit.
CORRECTED = (
    "https://raw.githubusercontent.com/uiuc-kang-lab/text_to_sql_benchmarks/"
    "fe766045c55b6875a43b30e9ac7683df5582f8cf/data"
)
HOME = Path(__file__).resolve().parent.parent / "data" / "bird"


def main() -> None:
    inputs = HOME / "input"
    if len(list((inputs / "sources").glob("*.sqlite"))) == 11:
        print("Databases are already here.")
    else:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            outer = _download(DATABASES, folder / "dev.zip")
            with zipfile.ZipFile(outer) as archive:
                inner = next(n for n in archive.namelist() if n.endswith("dev_databases.zip"))
                _extract(archive, inner, folder / "databases.zip")
            with zipfile.ZipFile(folder / "databases.zip") as archive:
                for name in archive.namelist():
                    if name.endswith(".sqlite") and "__MACOSX" not in name:
                        _extract(archive, name, inputs / "sources" / PurePosixPath(name).name)

    _download(f"{CORRECTED}/arcwise_plat_full_with_diff.json", HOME / "questions.json")
    with httpx2.Client(timeout=60) as client:
        for source in sorted((inputs / "sources").glob("*.sqlite")):
            print(f"Downloading column descriptions for {source.stem}")
            folder = inputs / "descriptions" / source.stem
            folder.mkdir(parents=True, exist_ok=True)
            for table in table_names(source):
                name = f"{table}.csv"
                url = f"{CORRECTED}/schemas/{source.stem}/database_description/{name}"
                response = client.get(url)
                if response.status_code == 404:
                    print(f"  no description for {table}")
                    continue
                response.raise_for_status()
                (folder / name).write_bytes(response.content)

    # The services see only the business notes. Questions and reference answers stay outside
    # `input`, which is the only folder that the build job can read.
    questions = json.loads((HOME / "questions.json").read_text("utf-8"))
    notes = {
        (question["db_id"], question["evidence"].strip())
        for question in questions
        if (question["evidence"] or "").strip()
    }
    definitions = [{"source": source, "text": text} for source, text in sorted(notes)]
    (inputs / "definitions.json").write_text(
        json.dumps(definitions, ensure_ascii=False, indent=1), "utf-8"
    )
    print(f"{len(questions)} questions, {len(definitions)} definitions in {HOME}")


def _download(url: str, target: Path) -> Path:
    print(f"Downloading {url}")
    with httpx2.stream("GET", url, follow_redirects=True, timeout=60) as response:
        response.raise_for_status()
        with target.open("wb") as file:
            for chunk in response.iter_bytes(1 << 20):
                file.write(chunk)
    return target


def _extract(archive: zipfile.ZipFile, name: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(name) as source, target.open("wb") as file:
        shutil.copyfileobj(source, file, 1 << 20)


if __name__ == "__main__":
    main()
