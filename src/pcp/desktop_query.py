"""Pure, branch-local typing for Desktop search. The caller assigns opaque read IDs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from string import punctuation

from pcp.writing.menu import State, menu

MAX_BYTES = 128
MAX_HISTORY = 64
_EXTENSIONS = (".txt", ".md", ".csv", ".pdf", ".json", ".xlsx", ".docx", ".png", ".jpg")
_ACCENTS = "äöüßáàâãåæąăçćčďđéèêëęěğíìîïłńñňóòôõøœőřśšşťúùûůűýÿźżž"


@dataclass(frozen=True, slots=True, repr=False)
class Query:
    text: str = ""
    _mode: str = "spell"
    _upper: bool = False
    _hex: str = ""
    # Editing only appends, so an undo step needs the previous length, not a copy of the text.
    _history: tuple[tuple[int, str, bool, str], ...] = ()

    def __post_init__(self):
        if not self.text.isprintable() or len(self.text.encode()) > MAX_BYTES:
            raise ValueError("Search text must be printable and fit in 128 UTF-8 bytes.")

    def extend(self, fragment):
        """Append a complete literal suggestion as one reversible choice."""
        state = (len(self.text), self._mode, self._upper, self._hex)
        return Query(self.text + fragment, _history=(*self._history, state)[-MAX_HISTORY:])


def choices(q: Query) -> list[tuple[str, Query]]:
    """Offer literal additions without the writing menu's sentence and draft transitions."""
    items = []
    if q._history:
        length, mode, upper, code = q._history[-1]
        items.append(("UNDO", Query(q.text[:length], mode, upper, code, q._history[:-1])))
    remaining = MAX_BYTES - len(q.text.encode())
    if not remaining:
        return items
    history = (*q._history, (len(q.text), q._mode, q._upper, q._hex))[-MAX_HISTORY:]

    def switch(label, mode, *, upper=q._upper, code=""):
        items.append((label, Query(q.text, mode, upper, code, history)))

    def append(label, value, mode="spell"):
        if len(value.encode()) <= remaining:
            items.append((label, Query(q.text + value, mode, False, "", history)))

    for mode, label in (
        ("spell", "SPELL"),
        ("words", "WORDS"),
        ("number", "NUMBERS"),
        ("symbols", "SYMBOLS"),
        ("international", "INTERNATIONAL"),
    ):
        if q._mode != mode:
            switch(label, mode)
    if q._mode in ("spell", "words", "international"):
        switch("LOWERCASE" if q._upper else "UPPERCASE", q._mode, upper=not q._upper)
    if q._mode == "spell":
        for digit in "0123456789":
            append("DIGIT " + digit, digit, "number")
    append("SPACE", " ")
    for symbol in punctuation if q._mode == "symbols" else ".-_":
        append("SYMBOL " + symbol, symbol, "number" if q._mode == "number" and symbol == "." else "spell")

    if q._mode in ("spell", "words", "number"):
        # Rank against the current word only. Keep earlier separators, digits and case verbatim.
        match = re.search(r"[a-zA-Z]+$", q.text) if q._mode == "spell" else None
        prefix = match[0] if match else ""
        state = State(current=prefix, mode=q._mode, upper=q._upper)
        # A completion and a fragment can represent the same literal addition here.
        # Ask for up to three extras to keep 15 distinct predictions.
        suggestions = set()
        for option in menu(state, 18, "prefix"):
            label = option.caption.partition(" · ")[0]
            if label.startswith(("LETTER ", "WORD ", "APPEND ", "COMPLETE ", "DIGIT ")):
                value = option.target.text[len(prefix) :]
                if label.startswith(("APPEND ", "COMPLETE ")):
                    if value in suggestions or len(suggestions) >= 15:
                        continue
                    suggestions.add(value)
                append(label, value, "number" if q._mode == "number" else "spell")
    elif q._mode == "symbols":
        for extension in _EXTENSIONS:
            append("EXT " + extension, extension)
    elif q._mode == "international":
        switch("UNICODE", "unicode")
        for letter in _ACCENTS.replace("ß", "ẞ").upper() if q._upper else _ACCENTS:
            append("LETTER " + letter, letter)
    elif q._mode == "unicode":
        # Less common scripts can be entered one printable code point at a time.
        if q._hex:
            value = chr(int(q._hex, 16))
            if value.isprintable():
                append(f"INSERT {value} · U+{q._hex}", value)
        if len(q._hex) < 6:
            for digit in "0123456789ABCDEF":
                code = q._hex + digit
                if int(code, 16) <= 0x10FFFF:
                    switch(f"HEX {digit} · U+{code}", "unicode", code=code)
    return items
