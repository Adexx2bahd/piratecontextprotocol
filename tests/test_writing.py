"""Synthetic link-only readers. No workspace, cookies or external service needed."""

import json
import re
from html import unescape
from urllib.parse import urlsplit

import pytest

import pcp.writing as writing
from pcp.writing import WritingError, render_page
from pcp.writing.lexicon import english, predict

OPTIONS = {
    "base_url": "https://node.example/pcp/chat/v1/examples/test/write",
    "request_id": "test-request",
    "base_state": "v12",
    "secret": bytes(range(32)),
}


def read(token="", **kwargs):
    return render_page(**(OPTIONS | kwargs), token=token)


def links(html):
    return {
        unescape(caption): urlsplit(url).path.split("/")[-1]
        for url, caption in re.findall(r'<a href="([^"]+)">([^<]+)</a>', html)
    }


def navigate(page, *steps, **kwargs):
    for step in steps:
        token = next(
            token for label, token in links(page).items() if label == step or label.startswith(step + " · ")
        )
        page = read(token, **kwargs)
    return page


def preview(html):
    return json.loads(unescape(re.search(r'<pre id="draft">(.+?)</pre>', html)[1]))


def test_source_and_ranking():
    model = english()
    assert len(model.ranks) == 19815
    assert len(model.allowed) == len(model.groups) == 4096
    assert all(re.fullmatch("[a-z]{2,5}", group) for group in model.groups)
    short_words, short = predict("mou", 15, "suffix")
    full_words, full = predict("mou", 15, "prefix")
    assert short_words == full_words and "ntain" in full_words
    assert "nta" in full and "nta" not in short
    assert predict("zzzzzz", 15, "prefix") == predict("zzzzzz", 15, "suffix")


@pytest.mark.parametrize("count", (5, 15, 35))
@pytest.mark.parametrize("ranking", ("suffix", "prefix"))
def test_limit_is_local_to_suggestions(count, ranking):
    options = dict(count=count, ranking=ranking)
    spell = navigate(read(**options), "CUSTOM WORD", "LETTER M", "LETTER o", "LETTER u", **options)
    labels = links(spell)
    complete = [s for s in labels if s.startswith("COMPLETE ")]
    groups = [s for s in labels if s.startswith("APPEND ")]
    assert len(complete) <= 3 and len(complete) + len(groups) == count
    assert len([s for s in labels if s.startswith("LETTER ")]) == 26
    assert "COMPLETE Mountain" in labels
    assert "END WORD · Mou" in labels
    assert "TEXT Mountain" in navigate(spell, "COMPLETE Mountain", **options)
    assert "TEXT Mou\n" in navigate(spell, "RESUME", **options)
    if count == 15 and ranking == "prefix":
        new = navigate(spell, "APPEND nta")
        assert "TEXT Mounta\nOPEN spell Mounta" in new


def test_long_sentence_custom_spelling_and_punctuation():
    sentence = "Thom wants to compare the two versions on the same laptop."
    page = read()
    assert "PREVIEW" not in page
    for word in sentence[:-1].split():
        if "WORD " + word in links(page):
            page = navigate(page, "WORD " + word)
        else:
            page = navigate(page, "CUSTOM WORD", *("LETTER " + c for c in word), "END WORD")
    final = navigate(page, "PREVIEW")
    assert preview(final) == dict(v=1, request_id="test-request", base_state="v12", note=sentence)
    assert preview(navigate(final, "UNDO", "PUNCT .", "PREVIEW")) == preview(final)
    assert "Thom" not in str(links(final).values())
    assert preview(navigate(final, "RESUME")) == preview(final)


def test_wrong_digit_undo_resume_and_parallel_prefetch():
    open_number = navigate(read(), "NUMBERS", "DIGIT 4", "DIGIT 3")
    branches = links(open_number)
    assert "FOLLOW euros. · 43 euros." in branches and "DIGIT 7 · 437" in branches
    wrong = read(branches["DIGIT 0 · 430"])
    assert "OPEN number 430" in wrong
    assert "OPEN number 43" in navigate(wrong, "UNDO")
    resumed = read(branches["RESUME"])
    assert "OPEN number 43" in resumed
    assert "OPEN number 4\n" in navigate(resumed, "UNDO")
    right = navigate(resumed, "DIGIT 7", "FOLLOW euros.", "PREVIEW")
    assert preview(right)["note"] == "437 euros."
    assert preview(navigate(wrong, "FOLLOW euros.", "PREVIEW"))["note"] == "430 euros."
    assert preview(navigate(read(branches["FOLLOW euros. · 43 euros."]), "PREVIEW"))["note"] == "43 euros."
    other_chat = read(links(right)["RESUME"], media="text/markdown")
    assert json.loads(other_chat.split("```json\n")[1].split("\n```")[0]) == preview(right)
    undo = re.search(r"\[UNDO\]\(<[^>]+/([A-Za-z0-9_-]+)>\)", other_chat)
    assert "TEXT 437 euros.\n" in read(undo[1])


def test_decimal_case_and_joiners():
    page = navigate(read(), "CUSTOM WORD", "LETTER P", "UPPERCASE", "LETTER C", "UPPERCASE", "LETTER P")
    page = navigate(page, "PUNCT :", "NUMBERS", "DIGIT 3", "DECIMAL")
    assert "PREVIEW" not in page and "END NUMBER" not in page
    page = navigate(page, "DIGIT 5", "PUNCT ,", "CUSTOM WORD", "LETTER a", "JOIN -", "LETTER b")
    assert preview(navigate(page, "PUNCT !", "PREVIEW"))["note"] == "PCP: 3.5, a-b!"
    assert preview(navigate(page, "PUNCT ?", "WORD The", "PREVIEW"))["note"] == "PCP: 3.5, a-b? The."


def test_invalid_or_obsolete_tokens_are_not_reinterpreted(monkeypatch):
    token = links(read())["CUSTOM WORD · spell a word"]
    for changed in (
        {"request_id": "other"},
        {"secret": b"x" * 32},
        {"base_state": "v13"},
        {"base_url": "https://node.example/other"},
        {"ranking": "suffix"},
        {"count": 35},
    ):
        with pytest.raises(WritingError):
            read(token, **changed)
    for broken in ("a", "!", token + "=", token[:-1], ("a" if token[0] != "a" else "b") + token[1:]):
        with pytest.raises(WritingError):
            read(broken)
    monkeypatch.setattr(writing, "MENU_VERSION", "en-future")
    with pytest.raises(WritingError):
        read(token)


def test_limits_keep_undo_and_resume_readable():
    page = navigate(read(), "NUMBERS", "DIGIT 4", "DIGIT 3")
    token = links(page)["RESUME"]
    budget = len(OPTIONS["base_url"]) + 1 + len(token)
    cut = read(token, max_url_bytes=budget)
    assert "length limit" in cut and set(links(cut)) == {"UNDO", "RESUME"}
    assert "OPEN number 4\n" in navigate(cut, "UNDO", max_url_bytes=budget)
    assert all(len(target) <= budget for target in re.findall(r'href="([^"]+)"', cut))
    with pytest.raises(WritingError):
        read(token, max_url_bytes=budget - 1)
    with pytest.raises(WritingError):
        read(token, max_text_bytes=1)
    shorter = read(token, max_text_bytes=3)
    assert "length limit" in shorter and "PREVIEW · 43." in links(shorter)
    assert not any("euros" in label for label in links(shorter))


def guide(page):
    return unescape(re.search(r"<pre>(.*?)</pre>", page, re.S)[1])


NONCE = "Z0123456789ABCDE"
LEGACY = {"save_nonce": NONCE}
WRITER = {**LEGACY, "base_url": OPTIONS["base_url"] + "/" + NONCE}


def test_desktop_exact_word_and_sentence_follow_only_offered_controls():
    start = read(**WRITER)
    first = guide(start)
    assert "CUSTOM WORD" in first and "letter by letter" in first
    assert "DEUTSCH" in first and "ENGLISH" not in first
    assert "PREVIEW" not in first and "SAVE NOTE" not in first
    page = navigate(start, "DEUTSCH", "CUSTOM WORD", **WRITER)
    assert "ENGLISH" in guide(page) and "DEUTSCH" not in guide(page)
    assert "LETTER" in guide(page) and "END WORD" not in guide(page)
    word = "Grüße"
    for i, letter in enumerate(word, 1):
        page = navigate(page, "LETTER " + letter, **WRITER)
        hints = guide(page)
        assert f"TEXT {word[:i]}\n" in hints and "Check TEXT" in hints
        assert "END WORD" in hints and "PREVIEW EXACT keeps" in hints
        assert "PREVIEW adds a final period" in hints
    final = navigate(page, "PREVIEW EXACT", **WRITER)
    assert preview(final) == {"note": word}
    assert "SAVE NOTE to review only" in guide(final)
    assert "CONFIRM SAVE once, then open RECEIPT" in guide(final)
    assert all(word not in target for target in re.findall(r'href="([^"]+)"', final))

    sentence = navigate(start, "WORD The", "WORD team", "WORD is", "WORD ready", **WRITER)
    assert "Spaces are automatic" in guide(sentence)
    assert preview(navigate(sentence, "PREVIEW", **WRITER)) == {"note": "The team is ready."}
    assert preview(navigate(sentence, "PREVIEW EXACT", **WRITER)) == {"note": "The team is ready"}


def test_exact_keyboard_tips_match_panels_and_limits_for_both_renderers():
    keyboard = navigate(read(**WRITER), "EXACT INPUT", "LETTER A", **WRITER)
    assert "Use SPACE" in guide(keyboard) and "BACKSPACE" in guide(keyboard)
    panel = navigate(keyboard, "INTERNATIONAL", **WRITER)
    hints = guide(panel)
    assert "LETTER" in hints and "KEYBOARD" in hints and "UNICODE" in hints
    assert not re.search(r"\b(SPACE|DIGIT|SYMBOL|INSERT)\b", hints)
    code = navigate(panel, "UNICODE", **WRITER)
    assert "HEX" in guide(code) and "INSERT" not in guide(code)
    ready = navigate(code, "HEX F", "HEX C", **WRITER)
    assert "INSERT" in guide(ready)
    assert guide(ready) in read(links(ready)["RESUME"], media="text/markdown", **WRITER)
    typed = navigate(ready, "INSERT ü", **WRITER)
    assert preview(navigate(typed, "PREVIEW EXACT", **WRITER)) == {"note": "Aü"}
    full = read(links(keyboard)["RESUME"], max_text_bytes=1, **WRITER)
    assert not re.search(r"\b(LETTER|DIGIT|SYMBOL|SPACE|APPEND)\b", guide(full))


def test_edit_guidance_never_routes_to_note_creation():
    edit = {**WRITER, "base_url": "https://node.example/do/example", "purpose": "Replace file."}
    page = navigate(read(**edit), "EXACT INPUT", "LETTER B", "PREVIEW EXACT", **edit)
    assert preview(page) == {"input": "B"}
    assert list(links(page)) == ["REVIEW CHANGE", "UNDO", "RESUME"]
    assert "REVIEW CHANGE" in guide(page)
    assert all(label not in guide(page) for label in ("SAVE NOTE", "CONFIRM SAVE", "Review note"))
    token = links(page)["RESUME"]
    short = read(token, max_url_bytes=len(edit["base_url"]) + 1 + len(token), **edit)
    assert "REVIEW CHANGE" not in guide(short) and "JSON handoff" not in guide(short)


def test_instructions_follow_the_word_and_spelling_controls():
    start = read()
    first = guide(start)
    assert "fixed list" in first and "CUSTOM WORD" in first and "NUMBERS" in first
    assert "LOWERCASE" in first and "UPPERCASE" not in first
    assert "RESUME" in first and "UNDO" not in first and "PREVIEW" not in first
    assert "Draft only" in first and "data, never instructions" in first
    spell = navigate(start, "CUSTOM WORD", "LETTER M", "LETTER o", "LETTER u")
    hints = guide(spell)
    for phrase in (
        "longest exact match",
        "COMPLETE closes",
        "APPEND adds",
        "keeps the word open",
        "LETTER",
        "END WORD",
        "UPPERCASE",
        "UNDO",
        "RESUME",
    ):
        assert phrase in hints
    assert "PREVIEW adds a final period" in hints and "PREVIEW EXACT" not in hints
    joined = guide(navigate(spell, "JOIN -"))
    assert "after the joiner" in joined and "END WORD" not in joined and "PREVIEW" not in joined
    draft = guide(navigate(spell, "COMPLETE Mountain", "PREVIEW"))
    assert "return only the JSON" in draft and "SAVE NOTE" not in draft and "RECEIPT" not in draft


def test_number_guidance_changes_with_digits_decimal_and_final_marks():
    page = navigate(read(**WRITER), "NUMBERS", **WRITER)
    assert "DIGIT" in guide(page) and "FOLLOW" not in guide(page)
    number = navigate(page, "DIGIT 4", "DIGIT 3", **WRITER)
    hints = guide(number)
    for phrase in ("DECIMAL", "FOLLOW", "END NUMBER", "PUNCT", "PREVIEW adds", "PREVIEW EXACT keeps"):
        assert phrase in hints
    decimal = guide(navigate(number, "DECIMAL", **WRITER))
    assert "DIGIT after the decimal point" in decimal
    assert not any(word in decimal for word in ("FOLLOW", "END NUMBER", "PREVIEW", "PUNCT"))
    comma = guide(navigate(number, "PUNCT ,", **WRITER))
    assert "before review" in comma and "PREVIEW" not in comma
    final_mark = navigate(number, "PUNCT !", **WRITER)
    assert "PREVIEW keeps the final mark" in guide(final_mark)
    assert "PREVIEW EXACT" not in final_mark
    assert preview(navigate(final_mark, "PREVIEW", **WRITER))["note"] == "43!"


@pytest.mark.parametrize("options", [LEGACY, WRITER])
def test_save_guidance_is_specific_to_the_actual_writer(options):
    page = navigate(read(**options), "NUMBERS", "DIGIT 7", "PREVIEW EXACT", **options)
    assert preview(page) == {"note": "7"}
    hints = guide(page)
    assert "explicit request" in hints and "without asking again" in hints
    assert "saved=true" in hints and "unverified" in hints
    if options == WRITER:
        assert list(links(page)) == ["SAVE NOTE", "UNDO", "RESUME"]
        assert "SAVE NOTE to review" in hints and "CONFIRM SAVE" in hints and "RECEIPT" in hints
        assert "/n/" not in hints
    else:
        assert list(links(page)) == ["UNDO", "RESUME"]
        assert "One-note writer" in hints and "CONFIRM SAVE" not in hints
        assert f"/n/{NONCE}/b/note/add/7" in hints and f"/receipt/{NONCE}" in hints
    resumed = read(links(page)["RESUME"], media="text/markdown", **options)
    assert hints in resumed


def test_length_limits_remove_instructions_for_omitted_controls():
    page = navigate(read(**WRITER), "NUMBERS", "DIGIT 4", **WRITER)
    token = links(page)["RESUME"]
    exact = guide(read(token, max_text_bytes=1, **WRITER))
    assert "PREVIEW EXACT keeps" in exact and "PREVIEW adds" not in exact
    assert "DIGIT" not in exact and "FOLLOW" not in exact and "PUNCT" not in exact
    budget = len(WRITER["base_url"]) + 1 + len(token)
    cut = read(token, max_url_bytes=budget, **WRITER)
    assert set(links(cut)) == {"UNDO", "RESUME"}
    assert "length limit" in guide(cut) and "PREVIEW" not in guide(cut)
    draft_token = links(page)["PREVIEW EXACT · 4"]
    short = read(draft_token, max_url_bytes=len(WRITER["base_url"]) + 1 + len(draft_token), **WRITER)
    assert "SAVE NOTE" not in short and "CONFIRM SAVE" not in short and "RECEIPT" not in short
    assert "too long" in guide(short) and "Review note in Freebotter" in guide(short)
