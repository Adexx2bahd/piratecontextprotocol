"""Small, offline sentence vectors for the Desktop memory navigator.

Desktop ships the static MinishLab blink-multilingual-64M table at four bits per
weight. The server and minimal library installs can run without this optional
resource. Loading it never requires network, native ML libraries or a model VM.
"""

from __future__ import annotations

import hashlib
import math
import struct
import sys
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path

TABLE_SHA256 = "56e0466d36a58920499c9e2907f586be26cd30fb79a64dffebfd20919545a07e"
PACKED = 130
DIM = 256
COUNT = 250000
EXTRA = 220000
_EXPAND = tuple(divmod(i, 16) for i in range(256))
_PUNCTUATION = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_" + chr(96) + "{|}~")


def normalize(values):
    norm = math.hypot(*values)
    return tuple(value / norm for value in values) if norm else ()


def similarity(a, b):
    if not a or not b:
        return 0.0
    if hasattr(math, "sumprod"):
        return math.sumprod(a, b)
    return sum(x * y for x, y in zip(a, b, strict=True))


def _words(text):
    """Split punctuation and 100-character chunks for the uncased WordPiece vocabulary."""
    word = []
    for c in unicodedata.normalize("NFC", text).lower():
        kind = unicodedata.category(c)
        word_break = c.isspace() or kind.startswith("C")
        punct = c in _PUNCTUATION or kind.startswith("P")
        if word_break or punct or len(word) == 100:
            if word:
                yield "".join(word)
                word.clear()
        if punct:
            yield c
        elif not word_break:
            word.append(c)
    if word:
        yield "".join(word)


class Vectors:
    """The shared cache contains public vocabulary entries only, never input text."""

    def __init__(self, path):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 36 * 1024 * 1024:
            raise ValueError("Invalid memory model resource.")
        buf = path.read_bytes()
        if hashlib.sha256(buf).hexdigest() != TABLE_SHA256:
            raise ValueError("Unexpected local memory model.")
        magic, size = struct.unpack_from("<4sI", buf)
        words = buf[8 : 8 + size].decode().split("\n")
        if magic != b"FBV1" or len(words) != COUNT or 8 + size + COUNT * PACKED != len(buf):
            raise ValueError("Invalid memory model layout.")
        self.vocab = {word: i for i, word in enumerate(words)}
        self.rows = memoryview(buf)[8 + size :]
        self.extra = {word[0] for word in words[EXTRA:]}
        self.sizes = {}
        for word in words:
            self.sizes[word[0]] = max(self.sizes.get(word[0], 0), len(word))

    def _pieces(self, word):
        start = 0
        while start < len(word):
            lead = word[start]
            # Multilingual added tokens include common Chinese and Japanese words.
            multi = lead in self.extra
            prefix = "" if start == 0 or multi else "##"
            max_len = 8 if multi else self.sizes.get("#" if prefix else lead, 30)
            for end in range(min(start + max_len, len(word)), start, -1):
                piece = self.vocab.get(prefix + word[start:end])
                if piece is not None and piece > 1:
                    yield piece
                    start = end
                    break
            else:
                start += 1

    def _vector(self, counts):
        sums = [0.0] * DIM
        for index, count in counts.items():
            pos = PACKED * index
            factor = struct.unpack_from("<e", self.rows, pos)[0] * count
            for i, value in enumerate(self.rows[pos + 2 : pos + PACKED]):
                high, low = _EXPAND[value]
                sums[2 * i] += (high - 7) * factor
                sums[2 * i + 1] += (low - 7) * factor
        return normalize(sums)

    def encode(self, text, *, max_tokens=256):
        counts = Counter()
        n = 0
        for word in _words(text):
            for index in self._pieces(word):
                counts[index] += 1
                n += 1
                if n >= max_tokens:
                    return self._vector(counts)
        return self._vector(counts)


def _resource():
    # Tauri installs this as a separate read-only resource. A one-file owner
    # must not decompress a multilingual table on every unrelated startup.
    if getattr(sys, "frozen", False):
        binary = Path(sys.executable).absolute().parent
        if binary.name in ("binaries", "debug", "release") and (binary / "blink.q4").is_file():
            return binary / "blink.q4"  # build-time sidecar check
        if sys.platform == "darwin":
            return binary.parent / "Resources" / "blink.q4"
        if sys.platform == "linux":
            return binary.parent / "lib" / "Freebotter" / "blink.q4"
        return binary / "blink.q4"
    module = Path(__file__).absolute()
    if module.parents[1].name == "src":
        return module.parents[2] / "desktop" / "models" / "blink.q4"
    return module.with_name("blink.q4")


@lru_cache(maxsize=1)
def vectors():
    try:
        return Vectors(_resource())
    except (OSError, ValueError):
        return None
