"""One pure menu per state. Actions are addressed by their positions within a menu version."""

from dataclasses import dataclass, replace
from itertools import islice
from string import ascii_lowercase, digits

from pcp.writing.lexicon import english, predict

# Bump for every change in ordering, spelling rules or state transitions.
MENU_VERSION = "en-1"


@dataclass(frozen=True)
class State:
    closed: str = ""
    current: str = ""
    mode: str = "words"
    upper: bool = True
    language: str = "en"
    panel: str = ""
    code: str = ""

    @property
    def text(self) -> str:
        return " ".join(part for part in (self.closed, self.current) if part)

    def append(self, value: str):
        return replace(self, current=self.current + value, upper=False)

    def finish(self, ending: str = ""):
        text = self.text + ending
        return State(text, upper=text.endswith((".", "!", "?")), language=self.language)


@dataclass(frozen=True)
class Choice:
    section: str
    caption: str
    target: State


def menu(state: State, count: int, ranking: str) -> list[Choice]:
    if state.mode == "draft":
        return []
    choices = []

    def add(section: str, caption: str, target: State):
        choices.append(Choice(section, caption, target))

    def case(value: str) -> str:
        return value.capitalize() if state.upper else value

    word = state.current
    if state.mode == "words":
        add("Input", "CUSTOM WORD · spell a word", replace(state, mode="spell"))
        add("Input", "NUMBERS · start a number", replace(state, mode="number"))
        for raw in islice(english().ranks, 15):
            value = case(raw)
            add("Common words", f"WORD {value}", state.append(value).finish())
    elif state.mode == "spell":
        completions, fragments = predict(word, count, ranking)
        for tail in completions:
            value = case(tail)
            add("Next · close word", f"COMPLETE {word + value}", state.append(value).finish())
        for tail in fragments:
            value = case(tail)
            add("Next · keep typing", f"APPEND {value} · {word + value}", state.append(value))
        for letter in ascii_lowercase:
            value = case(letter)
            add("Alphabet", f"LETTER {value}", state.append(value))
        if word and word[-1].isalpha():
            for join in ("'", "-"):
                add("Alphabet", f"JOIN {join}", state.append(join))
    elif state.mode == "number":
        for digit in digits:
            add("Digits", f"DIGIT {digit} · {word + digit}", state.append(digit))
        if word and "." not in word:
            add("Digits", f"DECIMAL · {word}.", state.append("."))
        if word and word[-1].isdigit():
            for unit in ("euros", "dollars", "hours"):
                add("Follow with unit", f"FOLLOW {unit}. · {word} {unit}.", state.finish(f" {unit}."))
    if state.mode in ("words", "spell"):
        label = "LOWERCASE" if state.upper else "UPPERCASE"
        add("Input", label + " · next letter", replace(state, upper=not state.upper))
    if state.mode != "words":
        if not word or word.endswith((".", "-", "'")):
            return choices
        label = "END NUMBER" if state.mode == "number" else "END WORD"
        add("Input", f"{label} · {word}", state.finish())

    if state.text and state.text[-1].isalnum():
        for symbol in ".,!?:;":
            add("Punctuation", f"PUNCT {symbol}", state.finish(symbol))
    if state.text and state.text[-1] not in ",:;":
        text = state.text if state.text.endswith((".", "!", "?")) else state.text + "."
        add("Review", f"PREVIEW · {text}", State(text, mode="draft"))
    return choices
