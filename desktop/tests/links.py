"""Follow actual browser links, including fetch metadata on confirmations.

Uses only throwaway notes, files and a loopback WebSocket relay. No system
diagnostics, display capture, external page requests or real user files.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright
from short_prompt import prompt_address

from pcp import desktop, desktop_fs

ROOT = Path(__file__).resolve().parents[2]


class Tab:
    """Confine each private tab to a single, synthetic share and its own links."""

    def __init__(self, base):
        assert base.startswith("http://127.0.0.1:")
        self.base = base
        self.actions = 0

    async def open(self, engine):
        self.tab = await engine.new_page(service_workers="block")
        self.tab.set_default_timeout(6000)

        async def route(request):
            if request.request.method == "GET" and self.accepts(request.request.url):
                await request.continue_()
            else:
                await request.abort()

        await self.tab.route("**/*", route)
        await self.root()
        return self

    def accepts(self, url):
        return url == self.base or url.startswith(self.base + "/")

    async def root(self):
        response = await self.tab.goto(self.base)
        assert response.status == 200 and "no-store" in response.headers["cache-control"]
        await self.check()

    async def check(self):
        assert self.accepts(self.tab.url)
        assert "PRIVATE_QA" not in await self.tab.content()

    async def text(self):
        return await self.tab.inner_text("body")

    async def item(self, label):
        result = re.search(r"^OPEN (\d+) │ " + re.escape(label), await self.text(), re.M)
        assert result, label
        await self.follow("OPEN " + result[1])

    async def follow(self, *steps):
        for label in steps:
            link = self.tab.get_by_role("link", name=re.compile("^" + re.escape(label) + "( · |$)"))
            assert await link.count() == 1, label
            destination = await link.get_attribute("href")
            assert self.accepts(destination), label
            # Respect the rate limits of the real relay even on very fast CI hosts.
            await asyncio.sleep(0.13)
            async with self.tab.expect_response(
                lambda result, url=destination: result.url == url
            ) as response:
                await link.click()
            reply = await response.value
            assert reply.status == 200, (label, reply.status)
            await self.tab.wait_for_load_state()
            await self.check()
            self.actions += 1

    async def receipt(self, label="RECEIPT"):
        await self.follow(label)
        result = json.loads(await self.text())
        assert result["saved"] and result["code"] == "RECEIPT"
        return result


async def exercise(engine, work, relay):
    owner = desktop.Desktop(work / "Data")
    selected = work / "Chosen"
    selected.mkdir(parents=True)
    file = selected / "Checklist.md"
    file.write_bytes(b"One")
    source = selected / "Sea.jpg"
    source.write_bytes(b"\xff\xd8Synthetic image bytes")
    os.utime(source, (1712345678, 1712345678))
    endpoint = relay() if relay else nullcontext("local")
    async with endpoint as target, owner.listen():
        assert target == "local" or target.startswith("http://127.0.0.1:")
        await owner.command("set_relay", dict(relay=target))
        (item,) = await owner.command("select_files", dict(paths=[str(file)]))
        a = await owner.command("add_memory", dict(text="Order LG-7. See note.2 for the approval."))
        b = await owner.command("add_memory", dict(text="LG-7 approved at 437 EUR. Code L-77."))
        await owner.command("add_memory", dict(text="PRIVATE_QA LG-7 470 EUR"))
        share = await owner.command("start", dict(ttl=300, memories=[a, b], files=[item["id"]], write=True))
        writer = await Tab(prompt_address(share["prompt"], write=True)).open(engine)
        reader = await Tab(share["url"]).open(engine)
        assert reader.base != writer.base
        try:
            assert "ACCESS WRITE ENABLED" in await writer.text()
            assert "ACCESS READ ONLY" in await reader.text()
            await reader.follow("MEMORY 1", "RELATED 1", "CHECK VALUES")
            assert "437" in await reader.text() and "L-77" in await reader.text()
            assert "COMPOSE" not in await reader.text()
            await reader.follow("READ TOGETHER")
            assert f"BEGIN note.{b}" in await reader.text()
            assert "LG-7 approved at 437 EUR. Code L-77." in await reader.text()
            assert "COMPOSE" not in await reader.text()
            await writer.follow(
                "MEMORY 2", "APPEND NOTE", "EXACT INPUT", "SYMBOL !", "PREVIEW EXACT", "REVIEW CHANGE"
            )
            assert owner.data.memories()[-2]["text"].endswith(".")
            await writer.follow("CONFIRM CHANGE")
            assert "SAVED AND VERIFIED" in await writer.text()
            await writer.follow("RECENT WRITES")
            assert (await writer.receipt("RECEIPT 1"))["note"].endswith("L-77.!")
            await writer.root()
            await writer.follow(
                "COMPOSE",
                "EXACT INPUT",
                "LETTER Y",
                "LETTER e",
                "LETTER s",
                "PREVIEW EXACT",
                "SAVE NOTE",
                "AS DECISION",
            )
            assert len(owner.data.memories()) == 3
            await writer.follow("CONFIRM SAVE")
            proof = await writer.receipt()
            assert proof["note"] == "Yes" and proof["evidence"]["operation"] == "note/remember"
            assert owner.data.memory_records()[0]["kind"] == "decision"
            await reader.root()
            assert "L-77.!" in await reader.text() and "Yes" not in await reader.text()
            await writer.root()
            assert "Yes" in await writer.text()
            await writer.item("FILES")
            await writer.item("FILE Checklist.md")
            await writer.follow(
                "APPEND FILE",
                "EXACT INPUT",
                "LINE BREAK",
                "UPPERCASE",
                "LETTER T",
                "LETTER w",
                "LETTER o",
                "PREVIEW EXACT",
                "REVIEW CHANGE",
            )
            assert file.read_bytes() == b"One"
            await writer.follow("CONFIRM CHANGE")
            proof = await writer.receipt()
            assert file.read_bytes() == b"One\nTwo"
            assert proof["evidence"]["sha256"] == hashlib.sha256(file.read_bytes()).hexdigest()
        finally:
            await writer.tab.close()
            await reader.tab.close()
            await owner.command("stop", {})
        share = await owner.command("start", dict(ttl=300, terminal=True, folder=str(selected), write=True))
        assert "Freebotter terminal folder" in share["prompt"]
        terminal = await Tab(prompt_address(share["prompt"], write=True)).open(engine)
        try:
            await terminal.follow("COPY BY MONTH", "REVIEW PLAN")
            destination = selected / "2024-04" / "Sea.jpg"
            assert not destination.exists()
            await terminal.follow("CONFIRM PLAN")
            result = await terminal.receipt()
            assert "Copied 1 photo" in result["result"]
            assert source.read_bytes() == destination.read_bytes()
            assert owner.share.public()["writes"] == 1
        finally:
            await terminal.tab.close()
            await owner.command("stop", {})
        print(
            "Relay" if relay else "Local",
            "·",
            writer.actions + reader.actions + terminal.actions,
            "GETs by click · verified decisions, note and file appends, photo copy and separate reader",
        )


async def main(name):
    sys.path.insert(0, str(ROOT / "tests"))
    from test_desktop import relay

    opts = {"executable_path": os.environ.get("PCP_CHROMIUM")} if name == "chromium" else {}
    async with async_playwright() as browsers:
        engine = await getattr(browsers, name).launch(**opts)
        try:
            for origin in [None, relay]:
                with tempfile.TemporaryDirectory(prefix="pcp-fixture-", dir=ROOT / "desktop") as folder:
                    work = Path(folder).resolve()
                    with (
                        patch.object(desktop_fs, "local_roots", return_value={"Home": work}),
                        patch.object(desktop_fs, "_mounts", return_value={}),
                        patch.object(desktop_fs, "_fixed", return_value=True),
                    ):
                        await exercise(engine, work, origin)
        finally:
            await engine.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=["chromium", "webkit", "firefox"], default="chromium")
    asyncio.run(main(parser.parse_args().engine))
