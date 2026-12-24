"""Turns text into vectors that lie close together when the meaning is close.

The model is small and runs on the processor, so the language model keeps the graphics card.
"""

import os
from pathlib import Path
from typing import Protocol

import numpy as np
from tokenizers import Padding, Tokenizer, Truncation

from services.retrieval.model_files import FILES, NAME, fetch

# ONNX Runtime reports its use to Microsoft unless this is set before it is imported.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
import onnxruntime  # noqa: E402

MAX_TOKENS = 512  # What the model was trained on. The rest of a longer text is ignored.
BATCH = 32
QUESTION = "Represent this sentence for searching relevant passages: "  # The model expects this.


class Embedder(Protocol):
    name: str

    def passages(self, texts: list[str]) -> np.ndarray:
        """One row per text. Every row has length 1, so a product of two is their similarity."""

    def question(self, text: str) -> np.ndarray: ...


def load() -> Embedder:
    """The container images hold the files. Anywhere else, they are downloaded the first time."""
    default = Path(__file__).resolve().parents[2] / "data" / "models" / NAME
    folder = Path(os.environ.get("EMBEDDING_PATH") or default)
    fetch(folder)
    return BgeSmall(folder)


class BgeSmall:
    name = NAME

    def __init__(self, folder: Path):
        model, tokenizer = (str(folder / name) for name in FILES)
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = min(4, os.cpu_count() or 1)
        self.session = onnxruntime.InferenceSession(
            model, options, providers=["CPUExecutionProvider"]
        )
        self.tokenizer = Tokenizer.from_file(tokenizer).compile()

    def passages(self, texts: list[str]) -> np.ndarray:
        vectors = np.empty((len(texts), 384), np.float32)
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))  # Similar lengths together.
        for start in range(0, len(order), BATCH):
            rows = order[start : start + BATCH]
            vectors[rows] = self._run([texts[i] for i in rows])
        return vectors

    def question(self, text: str) -> np.ndarray:
        return self._run([QUESTION + text])[0]

    def _run(self, texts: list[str]) -> np.ndarray:
        encoded = self.tokenizer.encode_batch(
            texts, padding=Padding(), truncation=Truncation(MAX_TOKENS)
        )
        inputs = {
            "input_ids": [e.ids for e in encoded],
            "attention_mask": [e.attention_mask for e in encoded],
            "token_type_ids": [e.type_ids for e in encoded],
        }
        output = self.session.run(None, {k: np.array(v, np.int64) for k, v in inputs.items()})[0]
        first = output[:, 0]  # The first token stands for the whole text.
        return first / np.linalg.norm(first, axis=1, keepdims=True)
