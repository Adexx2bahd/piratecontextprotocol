"""Offline lower bound on English spelling choices and a scripted synthetic recovery."""

import json
import re
from html import unescape
from statistics import mean
from time import perf_counter

from pcp.writing import render_page
from pcp.writing.menu import State, menu

# Handwritten evaluation set. These targets are never inputs to prediction.
WORDS = """
adventure attention battery bicycle boundary building calendar camera candidate caption
cartography challenge chapter chocolate climate colleague combination community company comparison
competition computer conference connection constant construction consumer conversation correction country
deadline decision department description design dictionary direction discussion document education
electricity engine environment equipment evening example experience experiment explanation explorer
family feature feedback filename financial followup forest framework frequency future
gateway government hardware history hospital identity information international interview journey
keyboard language laptop library location management market meeting memory message
mountain movement network notebook number operation opportunity organization paragraph permission
planning platform position possible prediction presentation problem project question railway
recommendation registration reminder report research resource response result scientist settings
sharing shortcut software solution station support technology tomorrow university version
""".split()


def minimum(word, count, ranking):
    # Every successful prefix has exactly one open spelling state. Work backwards
    # to obtain its best achievable cost without choosing a word greedily.
    costs = {word: 1}  # END WORD
    for length in reversed(range(len(word))):
        prefix = word[:length]
        options = menu(State(current=prefix, mode="spell", upper=False), count, ranking)
        steps = []
        for action in options:
            nxt = action.target
            if nxt.mode == "words" and nxt.text == word:
                steps.append(1)
            if nxt.mode == "spell" and nxt.current in costs:
                steps.append(1 + costs[nxt.current])
        costs[prefix] = min(steps)
    return costs[""]


def scripted(count, ranking):
    """Follow printed links. Only the simulator decides which item to use."""
    token = ""
    undo = 0
    steps = 0
    start = perf_counter()
    for label in (
        "NUMBERS",
        "DIGIT 4",
        "DIGIT 3",
        "DIGIT 0",
        "UNDO",
        "RESUME",
        "DIGIT 7",
        "FOLLOW euros.",
        "PREVIEW",
        None,
    ):
        html = render_page(
            base_url="https://node.example/experiment",
            request_id="synthetic",
            base_state="v12",
            secret=bytes(range(32)),
            token=token,
            count=count,
            ranking=ranking,
        )
        if label is None:
            break
        links = re.findall(r'<a href="[^"]+/([\w-]+)">([^<]+)</a>', html)
        token = next(target for target, caption in links if unescape(caption).split(" · ")[0] == label)
        undo += label == "UNDO"
        steps += 1
    elapsed = (perf_counter() - start) * 1000
    result = json.loads(unescape(re.search(r'<pre id="draft">(.+?)</pre>', html)[1]))
    exact = result["note"] == "437 euros."
    print(f"recovery exact={exact} steps={steps} undo={undo} human_help=0 local_ms={elapsed:.2f}")
    if not exact:
        raise RuntimeError("Incorrect recovery")


if __name__ == "__main__":
    print(f"Spelling minimum across {len(WORDS)} words")
    for ranking in ("suffix", "prefix"):
        for count in (5, 15, 35):
            start = perf_counter()
            costs = [minimum(word, count, ranking) for word in WORDS]
            print(
                f"{ranking:6} {count:2}  {mean(costs):.2f} choices/word  total_ms={(perf_counter() - start) * 1000:.1f}"
            )
            scripted(count, ranking)
