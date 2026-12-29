"""Offline English suggestions. Keep target sentences and user data out of the model."""

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from functools import cache, lru_cache
from importlib.resources import files
from math import isqrt


def weight(rank: int) -> int:
    # Only ordinal ranks are available. Smooth them before summing prefix support.
    return isqrt(100_000_000 // rank)


def fragments(tail: str):
    for size in range(2, min(len(tail), 5) + 1):
        yield tail[:size]


def ordered(support: Counter, limit: int) -> tuple[str, ...]:
    # Account for the extra single-letter choices a longer fragment would save.
    return tuple(sorted(support, key=lambda g: (-support[g] * (len(g) - 1), g))[:limit])


@dataclass(frozen=True)
class Lexicon:
    ranks: dict[str, int]
    alphabetic: list[str]
    groups: tuple[str, ...]
    allowed: frozenset[str]
    suffix: dict[str, tuple[str, ...]]


@cache
def english() -> Lexicon:
    source = files(__package__).joinpath("english.txt").read_text("ascii")
    words, groups, suffixes = source.split("\n\n")[1:]
    ranks = {word: i for i, word in enumerate(words.split(), 1)}
    groups = tuple(groups.split())
    suffix = {}
    for line in suffixes.splitlines():
        key, *following = line.split()
        suffix[key] = tuple(following)
    return Lexicon(ranks, sorted(ranks), groups, frozenset(groups), suffix)


@lru_cache(maxsize=1024)
def _prefix(start: int, end: int, offset: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
    # Cache only indices in the static dictionary, never a draft or an unknown word.
    lex = english()
    matches = lex.alphabetic[start:end]
    completions = sorted(matches, key=lex.ranks.__getitem__)[:3]
    support = Counter()
    for word in matches:
        for group in fragments(word[offset:]):
            if group in lex.allowed:
                support[group] += weight(lex.ranks[word])
    return tuple(w[offset:] for w in completions), ordered(support, 35)


def predict(prefix: str, count: int, ranking: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return word-completing suffixes and fragments that keep the word open."""
    lex = english()
    key = prefix.lower()
    start = bisect_left(lex.alphabetic, key + "a")
    end = bisect_left(lex.alphabetic, key + "{")
    completions, full = _prefix(start, end, len(key)) if start < end else ((), ())
    fallback = lex.suffix.get(key[-2:], ())
    candidates = (full if ranking == "prefix" else ()) + fallback + lex.groups[:35]
    unique = tuple(dict.fromkeys(candidates))
    return completions, unique[: count - len(completions)]
