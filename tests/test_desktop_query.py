"""Simulate a reader following only the menus offered by Desktop."""

from dataclasses import FrozenInstanceError
from string import ascii_lowercase, punctuation

import pytest

from pcp.desktop_query import MAX_BYTES, MAX_HISTORY, Query, choices
from pcp.desktop_relay import _page


def options(query):
    offered = choices(query)
    assert len(offered) <= 110 and len(dict(offered)) == len(offered)
    assert all(label.isprintable() and len(label.encode()) <= 512 for label, _ in offered)
    assert all(
        not label.startswith(("FOLLOW", "PREVIEW", "SAVE", "WRITE", "END ", "SEARCH")) for label, _ in offered
    )
    assert all(
        isinstance(next_query, Query) and len(next_query.text.encode()) <= MAX_BYTES
        for _, next_query in offered
    )
    _page([], [{"label": label, "node": f"n{i}"} for i, (label, _) in enumerate(offered)])
    return dict(offered)


def walk(query, *steps):
    for step in steps:
        entries = options(query)
        query = next(target for label, target in entries.items() if label.partition(" · ")[0] == step)
    return query


def letters(word):
    return ["LETTER " + letter for letter in word]


@pytest.mark.parametrize(
    "target,steps",
    [
        ("Fjord", ["UPPERCASE", *letters("Fjord")]),
        ("budget.csv", [*letters("budget"), "SYMBOL .", *letters("csv")]),
        ("budget.csv", [*letters("budget"), "SYMBOLS", "EXT .csv"]),
        ("437", ["NUMBERS", "DIGIT 4", "DIGIT 3", "DIGIT 7"]),
        ("road map", [*letters("road"), "SPACE", *letters("map")]),
        ("the map", ["WORDS", "WORD the", "SPACE", *letters("map")]),
        (
            "a_B-2.5",
            [
                "LETTER a",
                "SYMBOL _",
                "UPPERCASE",
                "LETTER B",
                "SYMBOL -",
                "NUMBERS",
                "DIGIT 2",
                "SYMBOL .",
                "DIGIT 5",
            ],
        ),
        (
            "Übergröße",
            [
                "UPPERCASE",
                "INTERNATIONAL",
                "LETTER Ü",
                *letters("bergr"),
                "INTERNATIONAL",
                "LETTER ö",
                "INTERNATIONAL",
                "LETTER ß",
                "LETTER e",
            ],
        ),
        ("界", ["INTERNATIONAL", "UNICODE", "HEX 7", "HEX 5", "HEX 4", "HEX C", "INSERT 界"]),
    ],
)
def test_literal_queries(target, steps):
    query = walk(Query(), *steps)
    assert query.text == target


def test_prefix_suggestions_do_not_add_punctuation_or_spaces():
    query = walk(Query(), *letters("road"), "SYMBOL -", *letters("mou"))
    offered = options(query)
    suggestions = [q.text for label, q in offered.items() if label.startswith(("APPEND ", "COMPLETE "))]
    assert len(set(suggestions)) == len(suggestions) == 15
    assert offered["APPEND nta"].text == "road-mounta"
    assert offered["COMPLETE mountain"].text == "road-mountain"
    assert all(offered["LETTER " + c].text == "road-mou" + c for c in ascii_lowercase)
    assert sum(label.startswith("COMPLETE ") for label in offered) <= 3
    symbols = options(walk(query, "SYMBOLS"))
    assert all(symbols["SYMBOL " + c].text == query.text + c for c in punctuation)
    spaced = walk(query, "SPACE", "SPACE", "WORDS", "WORD the", "SPACE")
    assert spaced.text == "road-mou  the "
    assert "road-mou" not in repr(spaced)


def test_undo_restores_menu_and_prefetched_siblings_are_independent():
    initial = Query()
    assert initial == Query() and "UNDO" not in options(initial)
    with pytest.raises(FrozenInstanceError):
        initial.text = "changed"
    prefix = walk(initial, "NUMBERS", "DIGIT 4", "DIGIT 3")
    branches = options(prefix)
    correct = branches["DIGIT 7"]
    wrong = branches["DIGIT 0"]
    states = {prefix: "43", correct: "437", wrong: "430"}
    assert walk(wrong, "UNDO", "DIGIT 7") == correct
    assert walk(prefix, "SYMBOLS", "EXT .csv", "UNDO", "UNDO") == prefix
    assert choices(prefix) == choices(prefix)
    assert all(state.text == text for state, text in states.items())


def test_utf8_limit_history_and_invalid_control_characters():
    query = Query()
    for _ in range(MAX_BYTES - 2):
        query = walk(query, "LETTER x")
    international = walk(query, "INTERNATIONAL")
    assert "LETTER ẞ" not in options(walk(international, "UPPERCASE"))
    full = walk(international, "LETTER ü")
    assert len(full.text.encode()) == MAX_BYTES and set(options(full)) == {"UNDO"}
    for _ in range(MAX_HISTORY):
        full = walk(full, "UNDO")
    assert "UNDO" not in options(full)
    for invalid in ("x" * 129, "ü" * 65, "\t", "\n", "\0", "\u202e"):
        with pytest.raises(ValueError):
            Query(invalid)
    for code in ["0", "0A", "D800", "202E"]:
        pending = walk(Query(), "INTERNATIONAL", "UNICODE", *("HEX " + value for value in code))
        assert not pending.text and not any(label.startswith("INSERT ") for label in options(pending))
