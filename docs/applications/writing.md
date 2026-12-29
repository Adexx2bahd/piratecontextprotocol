# Experimental English writing

Choose **New note** in the regular webchat handoff, open **Optional sources and writing**, enable **Experimental English writing menu** and review the read scope before copying the start link. The ordinary JSON reply works throughout, including when a chat cannot follow links or needs characters outside this English menu.

## Write and review

- Pick a common word or **CUSTOM WORD**. In the spelling menu **COMPLETE** closes the word. **APPEND** keeps it open. All 26 letters remain available. **UPPERCASE** or **LOWERCASE** changes the next letter.
- **NUMBERS** starts a number. Follow **DIGIT 4**, then **DIGIT 3**. The choice **DIGIT 7** extends 43 to 437. Choosing **FOLLOW euros.** at 43 would produce 43 euros. **DECIMAL** waits for another digit. **PUNCT** attaches a mark directly to the preceding text.
- **UNDO** returns to the preceding menu. Copy the **RESUME** link privately to reopen the exact branch in another chat while access is active. Each link grants access to the shared context and the selected draft. Treat it as a secret.
- **PREVIEW** shows the proposed text with a final period unless it ends in a sentence mark. Check the full text and every digit. Return only the displayed JSON. Paste it in the cockpit, inspect the target, version and text, then confirm there. A link visit cannot select a winning branch or save a note. If the project has changed, review a fresh handoff.

## How links work

The server emits HTML or Markdown. Each link carries an authenticated, encrypted sequence of menu choices. Its key is specific to the handoff. The binding includes the request ID, read address, base version, menu revision, count and ranking. Bump `MENU_VERSION` when changing the menu or data. Reject invalid or outdated links. The caller checks grant scope, revocation and expiry at every request. Anyone who obtained a copy of the displayed text can retain that copy.

Alternative branches can be prefetched in any order. The server stores no last selection. Long histories make URLs larger. When another choice would exceed the configured URL or UTF-8 budget, its link is omitted and the reader can undo or use the ordinary JSON path.

## Offline English data

The bundled [English menu data](../../src/pcp/writing/english.txt) adapts david47k’s [Lists of the most frequently used (top) English words](https://github.com/david47k/top-english-wordlists/tree/b7585f32cee8e140001054ad5b0bbf373245c360), compiled from Google Books English ngrams 20120701 and licensed under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). The generator filters the 20,000 lower-case entries to 19,815 distinct ASCII words, preserves rank and derives the 4,096 highest-weight groups of two to five letters. The data supplies ranks. Relative frequency is estimated by inverse square root of rank.

The default spelling menu offers 15 suggestions, including up to three word completions. It ranks fragments matching the entire typed prefix by estimated support times letters saved, then fills remaining places using the latest two letters and general frequency. This menu leaves ordinary PCP NEXT limits unchanged.

From the repository root with the development environment installed, verify against the pinned source with `.venv/bin/python tools/build_writing.py --fetch --check`. For an offline rebuild, replace `--fetch` with `--source /path/to/top_english_words_lower_20000.txt` and omit `--check`. A SHA-256 pin guards the input. Reading and testing the menu requires no download. See the [synthetic comparison](../../experiments/writing/README.md).
