"""The files of the embedding model: a fixed version, checked after the download.

    python services/retrieval/model_files.py <folder>

Needs nothing but Python, so that the container images can fetch the files in a step of their own.
"""

import hashlib
import sys
import urllib.request
from pathlib import Path

NAME = "bge-small-en-v1.5"  # By BAAI, MIT license. This copy is made smaller for the processor.
REVISION = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
ADDRESS = f"https://huggingface.co/Qdrant/{NAME}-onnx-Q/resolve/{REVISION}"
FILES = {
    "model_optimized.onnx": "51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431",
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
}


def fetch(folder: Path) -> None:
    """Downloads what is not there yet, about 67 MB."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, checksum in FILES.items():
        file = folder / name
        if file.exists():
            continue
        print(f"Downloading {name}", flush=True)
        with urllib.request.urlopen(f"{ADDRESS}/{name}", timeout=60) as response:
            content = response.read()
        if hashlib.sha256(content).hexdigest() != checksum:
            raise ValueError(f"{name} is not the expected file.")
        partial = file.with_suffix(".partial")
        partial.write_bytes(content)
        partial.replace(file)


if __name__ == "__main__":
    fetch(Path(sys.argv[1]))
