"""Stands in for the embedding model, so that the tests need no download.

Texts are close if they share a word. A few words count as the same, to have something that only a
search by meaning can find.
"""

import re
import zlib

import numpy as np

SAME = {"physician": "doctors", "patrons": "customers"}


class FakeEmbedder:
    name = "fake"

    def passages(self, texts: list[str]) -> np.ndarray:
        vectors = np.zeros((len(texts), 256), np.float32)
        for row, text in enumerate(texts):
            vectors[row, 0] = 0.01  # So that a text without words has a length too.
            for word in re.findall(r"[a-z]+", text.lower()):
                place = zlib.crc32(SAME.get(word, word).encode()) % 256
                vectors[row, place] += 3 if word in SAME else 1
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)

    def question(self, text: str) -> np.ndarray:
        return self.passages([text])[0]
