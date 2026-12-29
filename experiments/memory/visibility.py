"""How much complete evidence is already visible at each GET?

Compare fixed actions on real read-only HTML pages. Unlike entry.py we
also count visible FULL suggestions if their exact source text is present.
The benchmark uses synthetic single-line records and longer meeting logs.
Its parser is specific to those fixtures and never handles private shares.
"""

import asyncio
import json
import random
import re
import tempfile
from collections import defaultdict
from html import unescape
from pathlib import Path
from statistics import mean
from urllib.parse import quote

import httpx
from entry import evidence
from evaluate import collection, read
from navigation import Reader
from passages import examples, meeting_log

from pcp.desktop import Desktop


def visible(page, documents):
    complete = evidence(page)
    text = unescape(page)
    # Short, unclipped records on the entry page also expose the whole text.
    for key, body in re.findall(r"^note\.(\d+) │ (.+)$", text, re.M):
        if body == documents[key]:
            complete[key] = body
    for key, body in re.findall(r"^(?:MATCH|RELATED) \d+ │ note\.(\d+) │ .*? │ FULL │ (.+)$", text, re.M):
        assert body == documents[key]
        complete[key] = body
    assert all(documents[key] == body for key, body in complete.items())
    return set(complete)


async def readings(reader, pages, first):
    """Make decisions using only offered controls, without looking up target IDs."""
    yield "base", pages
    links = reader.links(pages[-1])
    # Inspect the actual suggestion rows, not the instructions about excerpts.
    excerpts = re.findall(r"^((?:RELATED|MATCH) \d+) │ .*? │ EXCERPT │ ", pages[-1], re.M)
    if excerpts:
        action = "READ TOGETHER" if len(excerpts) > 1 else excerpts[0]
        yield "expand excerpts", [*pages, await reader.get(links[action])]
    else:
        yield "expand excerpts", pages
    for label in ["READ TOGETHER", first, "NEXT" if first == "MATCH 1" else "MORE RELATED"]:
        path = pages
        if label in links:
            path = [*path, await reader.get(links[label])]
        yield label, path
        if label == first:
            follow = reader.links(path[-1]).get("READ TOGETHER") if path is not pages else None
            yield first + " then READ TOGETHER", [*path, await reader.get(follow)] if follow else path


def summarize(samples):
    return {
        "tasks": len(samples),
        "full_targets": sum(x[0] for x in samples),
        "both": sum(x[0] == 2 for x in samples),
        "other_complete": sum(x[1] for x in samples),
        "mean_gets": round(mean(x[2] for x in samples), 2),
        "max_gets": max(x[2] for x in samples),
        "mean_html_bytes": round(mean(x[3] for x in samples)),
    }


async def exercise(folder, mode):
    if mode == "long":
        tasks, documents, ids = examples(1730)
    else:
        tasks = read("holdout.tsv")
        documents, ids = collection(tasks, ["entry", "evidence_a", "evidence_b", "decoy"], 7013)
        if mode == "mixed":
            # Pick long records without consulting the task labels.
            rng = random.Random(88421)
            for key in rng.sample(list(documents), len(documents) // 2):
                documents[key] = meeting_log(documents[key], rng)
    owner = Desktop(folder)
    async with owner.listen(), httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=30) as c:
        await owner.command("set_relay", dict(relay="local"))
        for key, body in documents.items():
            assert await owner.command("add_memory", dict(text=body)) == key
        await owner.command("add_memory", dict(text="PRIVATE_QA"))
        session = await owner.command("start", dict(memories=list(documents), ttl=3600))
        reader = Reader(session["url"], c)
        root = await reader.get(reader.base)
        search = re.search(r"Find: B(/n/[\w-]{16}/b/memory/find/)\{text\}", root)[1]
        page = await reader.get(reader.links(root)["AGENT MEMORY"])
        catalog = {}
        while True:
            controls = reader.links(page)
            catalog.update(controls)
            if "NEXT" not in controls:
                break
            page = await reader.get(controls["NEXT"])

        result = defaultdict(list)
        for row in tasks:
            detail = await reader.get(catalog["Read note." + ids[row["entry"]]])
            query = await reader.get(reader.base + search + quote(row["query"], safe=""))
            for start, base, first in [("note", [detail], "RELATED 1"), ("search", [root, query], "MATCH 1")]:
                async for action, pages in readings(reader, base, first):
                    shown = set().union(*(visible(p, documents) for p in pages))
                    gold = {ids[row[field]] for field in ("evidence_a", "evidence_b")}
                    size = sum(len(p.encode("utf-8")) for p in pages)
                    result[start + " / " + action].append(
                        (len(shown & gold), len(shown - gold), len(pages), size)
                    )
        await owner.command("stop", {})
        assert (await c.get(reader.base)).status_code == 404
    return {key: summarize(samples) for key, samples in result.items()}


async def main():
    with tempfile.TemporaryDirectory() as work:
        root = Path(work).resolve(strict=True)
        for name in ("short", "long", "mixed"):
            result = await exercise(root / name, name)
            print(json.dumps({name: result}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
