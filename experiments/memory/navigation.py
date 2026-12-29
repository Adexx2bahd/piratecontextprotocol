"""Follow actual, issued HTML links and read complete evidence in a loopback-only workspace.

Deliberately uses known evidence IDs to measure path length independently of
an individual chatbot's ability to decide which sources matter.
"""

import asyncio
import json
import re
import tempfile
from html import unescape
from pathlib import Path
from statistics import mean

import httpx
from evaluate import collection, read

from pcp.desktop import Desktop


class Reader:
    def __init__(self, base, web):
        assert base.startswith("http://127.0.0.1:")
        self.base = base
        self.web = web
        self.gets = 0

    async def get(self, url):
        assert url == self.base or url.startswith(self.base + "/")
        self.gets += 1
        response = await self.web.get(url)
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        assert "PRIVATE_QA" not in response.text and "WRITE ENABLED" not in response.text
        return response.text

    @staticmethod
    def links(page):
        nodes = {k: v for v, k in re.findall(r'<a href="([^"]+)">([^<]+)</a>', page)}
        for number, name in re.findall(r"^OPEN (\d+) │ ([^\n<]+)", page, re.MULTILINE):
            label = "OPEN " + number
            if label in nodes:
                nodes[unescape(name).partition(" · ")[0]] = nodes[label]
        return nodes

    async def list_walk(self, start, wanted, documents):
        if not wanted:
            return
        todo = set(wanted)
        current = await self.get(self.links(start)["All selected notes"])
        while todo:
            available = self.links(current)
            for key in sorted(todo):
                label = f"Read note.{key}"
                if label in available:
                    record = await self.get(available[label])
                    assert "NOTE TEXT\n" + documents[key] + "\nEND NOTE" in unescape(record)
                    todo.remove(key)
            if todo:
                current = await self.get(available["NEXT"])

    async def related_walk(self, start, wanted, documents):
        controls = self.links(start)
        hits = {
            k: n for n, k in re.findall(r"^RELATED (\d+) │ note\.(\d+) │", start, re.MULTILINE) if k in wanted
        }
        if len(hits) > 1:
            group = unescape(await self.get(controls["READ TOGETHER"]))
            for key in hits:
                assert documents[key] + "\nEND note." + key in group
        elif hits:
            for key, n in hits.items():
                detail = unescape(await self.get(controls["RELATED " + n]))
                assert "NOTE TEXT\n" + documents[key] + "\nEND NOTE" in detail
        await self.list_walk(start, wanted - hits.keys(), documents)
        return len(hits)


async def exercise(folder):
    tasks = read("holdout.tsv")
    docs, ids = collection(tasks, ["entry", "evidence_a", "evidence_b", "decoy"], 7013)
    owner = Desktop(folder)
    async with (
        owner.listen(),
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=30) as client,
    ):
        await owner.command("set_relay", dict(relay="local"))
        for key, text in docs.items():
            assert await owner.command("add_memory", dict(text=text)) == key
        await owner.command("add_memory", dict(text="PRIVATE_QA · visible only to the owner", pinned=True))
        session = await owner.command("start", dict(memories=list(docs), ttl=300))
        reader = Reader(session["url"], client)
        root = await reader.get(reader.base)
        page = await reader.get(reader.links(root)["AGENT MEMORY"])
        # Link catalog and entry cost are common setup. Report incremental
        # GETs for each strategy starting on exactly the same opened record.
        catalog = {}
        while True:
            links = reader.links(page)
            catalog.update(links)
            if "NEXT" not in links:
                break
            page = await reader.get(links["NEXT"])
        cases = []
        for row in tasks:
            entry = await reader.get(catalog["Read note." + ids[row["entry"]]])
            wanted = {ids[row["evidence_a"]], ids[row["evidence_b"]]}
            reader.gets = 0
            await reader.list_walk(entry, wanted, docs)
            baseline = reader.gets
            reader.gets = 0
            hits = await reader.related_walk(entry, wanted, docs)
            cases.append(dict(topic=row["topic"], related=hits, list_gets=baseline, next_gets=reader.gets))
        await owner.command("stop", {})
        assert (await client.get(reader.base)).status_code == 404
        return dict(
            records=len(docs),
            cases=len(cases),
            found_in_first_five=sum(r["related"] for r in cases),
            list_average=round(mean(r["list_gets"] for r in cases), 2),
            next_average=round(mean(r["next_gets"] for r in cases), 2),
            results=cases,
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        print(json.dumps(asyncio.run(exercise(Path(work).resolve(strict=True))), indent=2))
