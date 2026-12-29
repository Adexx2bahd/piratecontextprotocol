"""Reproduce the 4-bit, multilingual desktop memory table from two pinned MIT data files.

Supply a directory containing tokenizer.json and model.safetensors from
https://huggingface.co/minishlab/blink-multilingual-64M/tree/6107aafa513a61d25f7604a2f392f1c0caeca0c9
No network, pickle, executable model, training or user records are involved.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
from pathlib import Path

VOCABULARY_SHA256 = "ef35c27d219591f17dede1e0c14f4c5b9ccf5240faad4b1bb24bcbf51470b97d"
WEIGHTS_SHA256 = "e5709f744dde2ccdff6799e608308765cb55f7ca9287f33f38bfe2d4a965b3d0"
ROW = struct.Struct("<256f")
COUNT = 250000
MAGIC = b"FBV1"


def check(path, expected):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise SystemExit(f"Unexpected input file: {path.name}")


def quantize(row):
    # One FP16 scale per token preserves the learned relative word weights.
    peak = max(map(abs, row))
    scale = peak / 7 if peak else 1.0
    codes = [round(x / scale) + 7 for x in row]
    packed = bytes((a << 4) + b for a, b in zip(codes[::2], codes[1::2], strict=True))
    return struct.pack("<e", scale) + packed


def build(source, dest):
    tokenizer = source / "tokenizer.json"
    weights = source / "model.safetensors"
    check(tokenizer, VOCABULARY_SHA256)
    check(weights, WEIGHTS_SHA256)
    model = json.loads(tokenizer.read_text(encoding="utf-8"))
    vocab = model["model"]["vocab"]
    vocab.update({t["content"]: t["id"] for t in model["added_tokens"]})
    if sorted(vocab.values()) != list(range(COUNT)) or any("\n" in key for key in vocab):
        raise SystemExit("Unexpected tokenizer.")
    tokens = "\n".join(sorted(vocab, key=vocab.get)).encode()
    with weights.open("rb") as f, dest.open("xb") as out:
        length = struct.unpack("<Q", f.read(8))[0]
        header = json.loads(f.read(length))
        meta = {"dtype": "F32", "shape": [COUNT, 256], "data_offsets": [0, COUNT * ROW.size]}
        if header.get("embeddings") != meta:
            raise SystemExit("Unexpected tensor.")
        out.write(struct.pack("<4sI", MAGIC, len(tokens)))
        out.write(tokens)
        similarity = []
        for i in range(COUNT):
            row = ROW.unpack(f.read(ROW.size))
            packed = quantize(row)
            out.write(packed)
            if i % 100 == 0:
                scale = struct.unpack_from("<e", packed)[0]
                restored = [(x - 7) * scale for pair in packed[2:] for x in divmod(pair, 16)]
                norms = math.hypot(*row) * math.hypot(*restored)
                if norms:
                    similarity.append(sum(a * b for a, b in zip(row, restored, strict=True)) / norms)
    print(f"Sampled {len(similarity)} rows, mean cosine {sum(similarity) / len(similarity):.6f}.")
    with dest.open("rb") as f:
        print(hashlib.file_digest(f, "sha256").hexdigest(), dest.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    build(args.source, args.dest)
