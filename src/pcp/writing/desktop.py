"""Extra input modes for the multi-write Desktop menu only.

Public, deterministic choices keep private words out of dictionaries and logs.
Each choice is one reversible step in the same encrypted navigation branch.
"""

from __future__ import annotations

import re
from dataclasses import replace
from string import ascii_lowercase, digits, punctuation

from pcp.writing.lexicon import predict
from pcp.writing.menu import Choice, State, menu

VERSION = "desktop-2"
_ACCENTS = "áàâãåæąăçćčďđéèêëęěğíìîïłńñňóòôõøœőřśšşťúùûůűýÿźżž"
_GERMAN = """
der die das ein eine und zu ist ich wir im in für mit am an den von auf es nicht sich
haben hat werde wird wurden wurde als bis vom zum zur aber aus alle bei dem dieser
über mehr auch oder wenn noch kann sind war ja nein man so wie als um sein meine
ich möchte soll wichtig heute morgen nächste nächstes diese dieses immer nur bitte
bitte prüfen offen geplant kosten termin entscheidung projekt datei notiz ergebnis
zeit text stand aufgabe erinnerung bevorzugt woche monat euro freitag freigabe
bestätigt beschlossen erledigt aktualisiert geändert nachricht antwort sprache deutsch
budget betrag maximal höchstens rechnung kontakt besprechung kunden dokumente
einstellungen zusammenfassung einstellung nachfragen berücksichtigen einplanen
""".split()
_GROUPS = "en er ch de ein die und sch ich es te nd in be ver un ge che he is auf ei ie an st it ent ung ke zu gen lich ei ng".split()
# Small continuation menus common in notes. No project names or target sentences.
_NEXT = {
    "en": {
        "the": "next team project cost budget meeting new plan date first",
        "is": "ready now available approved due still set on open",
        "we": "will need have can should want decided",
        "to": "be do check use keep review call create update",
        "i": "prefer need want have use work will",
        "for": "the a my next tomorrow review monday",
        "next": "step week meeting month time",
        "please": "remember keep use send check review",
        "project": "is needs has budget status update",
        "budget": "is was for approved limit",
        "meeting": "is on at with notes",
        "prefer": "short concise clear direct answers replies",
    },
    "de": {
        "ich": "möchte habe bin bevorzuge arbeite brauche",
        "wir": "haben möchten müssen können sind treffen",
        "das": "ist nächste neue wird",
        "ist": "für am noch jetzt offen bestätigt fertig freigegeben",
        "bitte": "die das den morgen prüfen beachten merken",
        "für": "die den das heute morgen nächste",
        "wurde": "am bestätigt beschlossen freigegeben geändert",
        "am": "Montag Dienstag Mittwoch Donnerstag Freitag Samstag Sonntag",
    },
}


def _capital(value, upper):
    if not upper:
        return value
    return value[0].replace("ß", "ẞ").upper() + value[1:]


def _predict(prefix, upper, count, ranking, language):
    if language == "en":
        words, groups = predict(prefix, count, ranking)
    else:
        start = prefix.lower()
        matches = [
            w[len(start) :] for w in dict.fromkeys(_GERMAN) if w.startswith(start) and len(w) > len(start)
        ]
        words = matches[:3]
        groups = [w[:3] for w in matches if len(w) >= 2] + _GROUPS
    used = set()
    for part in words:
        value = _capital(part, upper)
        if value not in used:
            used.add(value)
            yield "COMPLETE", value
    for part in groups:
        if len(used) >= count:
            return
        value = _capital(part, upper)
        if value not in used:
            used.add(value)
            yield "APPEND", value


def _literal(s, count, ranking):
    items = []

    def switch(caption, **fields):
        items.append(Choice("Input", caption, replace(s, **fields)))

    def add(caption, value):
        items.append(
            Choice(
                "Exact input", caption, replace(s, closed=s.closed + value, upper=False, panel="", code="")
            )
        )

    if s.panel:
        switch("KEYBOARD", panel="", code="")
    if s.panel == "hex":
        if s.code:
            value = chr(int(s.code, 16))
            if value.isprintable():
                add("INSERT " + value + " · U+" + s.code, value)
        if len(s.code) < 6:
            for digit in "0123456789ABCDEF":
                whole = s.code + digit
                if int(whole, 16) <= 0x10FFFF:
                    switch(f"HEX {digit} · U+{whole}", code=whole)
        return items
    if s.panel == "symbols":
        for mark in punctuation + "€£¥°–—…„“”«»":
            add("SYMBOL " + mark, mark)
        add("LINE BREAK", "\n")
        add("TAB", "\t")
        switch("UNICODE", panel="hex")
    elif s.panel == "international":
        switch("UNICODE", panel="hex")
        switch("LOWERCASE" if s.upper else "UPPERCASE", upper=not s.upper)
        for letter in _ACCENTS + "äöüß":
            value = _capital(letter, s.upper)
            add("LETTER " + value, value)
    else:
        add("SPACE", " ")
        add("LINE BREAK", "\n")
        switch("LOWERCASE" if s.upper else "UPPERCASE", upper=not s.upper)
        switch("SYMBOLS", panel="symbols")
        switch("INTERNATIONAL", panel="international")
        switch("DEUTSCH" if s.language == "en" else "ENGLISH", language="de" if s.language == "en" else "en")
        match = re.search(r"[a-zA-ZäöüßÄÖÜẞ]+$", s.closed)
        if match:
            start = match[0]
            for label, part in _predict(start, s.upper, count, ranking, s.language):
                add("APPEND " + part + " · " + start + part, part)
        for letter in ascii_lowercase + "äöüß":
            value = _capital(letter, s.upper)
            add("LETTER " + value, value)
        for digit in digits:
            add("DIGIT " + digit, digit)
        for mark in ".,:!?-_/€":
            add("SYMBOL " + mark, mark)
        if s.text and not s.text[-1].isspace():
            items.append(
                Choice(
                    "Input",
                    "SMART WORDS",
                    State(s.text, upper=s.text.endswith((".", "!", "?")), language=s.language),
                )
            )
    if s.text:
        switch("BACKSPACE", closed=s.closed[:-1], panel="", code="")
    if s.text.strip():
        items.append(Choice("Review", "PREVIEW EXACT", State(s.text, mode="draft")))
    return items


def session_menu(s, count, ranking):
    if s.mode == "literal":
        return _literal(s, count, ranking)
    items = menu(s, count, ranking)
    if s.mode == "draft":
        return items
    if s.mode == "words":
        lower = s.text.casefold().split()
        prior = lower[-1] if lower else ""
        context = _NEXT[s.language].get(prior, "").split()
        defaults = (
            _GERMAN if s.language == "de" else [c.caption[5:] for c in items if c.caption.startswith("WORD ")]
        )
        words = [_capital(w, s.upper) for w in [*context, *defaults]]
        items = [c for c in items if not c.caption.startswith("WORD ")]
        items[2:2] = [
            Choice("Next words", "WORD " + w, s.append(w).finish()) for w in list(dict.fromkeys(words))[:15]
        ]
    elif s.mode == "spell":
        if s.language == "de":
            items = [c for c in items if not c.caption.startswith(("COMPLETE ", "APPEND "))]
            suggested = []
            for label, part in _predict(s.current, s.upper, count, ranking, s.language):
                if label == "COMPLETE":
                    suggested.append(
                        Choice("Next · close word", "COMPLETE " + s.current + part, s.append(part).finish())
                    )
                else:
                    suggested.append(
                        Choice(
                            "Next · keep typing", "APPEND " + part + " · " + s.current + part, s.append(part)
                        )
                    )
            items = suggested + items
        for char in "äöüß":
            value = _capital(char, s.upper)
            items.append(Choice("Alphabet", "LETTER " + value, s.append(value)))
    if s.mode in ("words", "spell"):
        items.append(
            Choice(
                "Input",
                "DEUTSCH" if s.language == "en" else "ENGLISH",
                replace(s, language="de" if s.language == "en" else "en"),
            )
        )
    if s.mode == "number" and s.current and s.current[-1].isdigit():
        for unit in ("Euro", "Uhr", "%", "€"):
            items.append(
                Choice("Follow with unit", f"FOLLOW {unit} · {s.current} {unit}", s.finish(" " + unit))
            )
    # Exact input starts with the existing text, without adding a space.
    literal = State(s.text, mode="literal", upper=s.upper and not s.text, language=s.language)
    items.append(Choice("Input", "EXACT INPUT", literal))
    return items
