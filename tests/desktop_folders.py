"""Opt-in real-time test of old and refreshed Desktop links on a local relay.

Each cycle lasts just over five minutes. --slow simulates an unresponsive
folder and four slow providers. All reads are restricted to generated files.
"""

import argparse
import asyncio
import json
import re
import threading
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import pytest
from test_desktop import link, relay

from pcp import desktop, desktop_fs, desktop_metrics

NAMES = (
    "Applications",
    "Desktop",
    "Documents",
    "Downloads",
    "Fixtures",
    "Movies",
    "Music",
    "Pictures",
    "Public",
)
DESKTOP = NAMES.index("Desktop")
MUSIC = NAMES.index("Music")


class Folders:
    """Inject delays into the synthetic file provider only."""

    def __init__(self, base, patch):
        self.home = base / "Grant"
        for name in NAMES:
            where = self.home / name
            (where / "Freebotter").mkdir(parents=True)
            for i in range(8):
                (where / f"{name}-Test_{i:02}.txt").write_text("NO_FILE_CONTENT", encoding="utf-8")
        (self.home / "Desktop/.hidden").write_text("NO_FILE_CONTENT", encoding="utf-8")
        self.blocked = threading.Event()
        self.lock = threading.Lock()
        self.delay = self.remaining = 0
        self.denied = False
        self.block_duration = 0

        def no_metrics(*args, **kwargs):
            raise AssertionError("No system diagnostics in this test")

        # No discovery of real volumes, user files or processes.
        for module in (desktop, desktop_fs):
            patch.setattr(module, "local_roots", lambda: {"Home": self.home})
        patch.setattr(desktop_fs, "_mounts", lambda: {})
        patch.setattr(desktop_fs, "_fixed", lambda _: True)
        patch.setattr(desktop_metrics, "sample_processes", no_metrics)
        patch.setattr(desktop_metrics, "sample_system", no_metrics)
        original = desktop_fs.SafeFS.children

        def children(fs, entry, *, limit):
            assert list(fs.roots) == ["Home"]
            if entry.name == "Music" and self.denied:
                if self.block_duration:
                    self.blocked.set()
                    time.sleep(self.block_duration)
                raise ValueError("HIDDEN_REASON")
            if entry.name in NAMES:
                with self.lock:
                    delay = self.delay if self.remaining else 0
                    self.remaining = max(0, self.remaining - 1)
                time.sleep(delay + 0.012)
            return original(fs, entry, limit=limit)

        patch.setattr(desktop_fs.SafeFS, "children", children)


class Reader:
    def __init__(self, url, client):
        assert url.startswith("http://127.0.0.1:")
        self.prefix = url + "/desk/v2/"
        self.client = client
        self.counts = Counter()

    async def get(self, url, expected=200):
        if not url.startswith(self.prefix):
            raise AssertionError("Unissued destination")
        try:
            page = await self.client.get(url)
        except (httpx.ReadError, httpx.ConnectError, httpx.RemoteProtocolError):
            self.counts["connection_errors"] += 1
            # One fresh connection for the same read. This entire session is read-only.
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=16) as retry:
                page = await retry.get(url)
            self.counts["connection_recovered"] += int(page.status_code == expected)
        if page.status_code == 429:
            self.counts["busy"] += 1
            assert page.headers["retry-after"] == "2"
            await asyncio.sleep(float(page.headers["retry-after"]) + 0.08)
            page = await self.client.get(url)
            self.counts["busy_recovered"] += int(page.status_code == expected)
        assert page.status_code == expected, (expected, page.status_code)
        assert not any(
            term in page.text for term in (".hidden", "HIDDEN_REASON", "NO_FILE_CONTENT", "NONCE:")
        )
        self.counts[str(expected)] += 1
        return page

    async def burst(self, controls, folders, cycle, elapsed, slow):
        folders.denied = elapsed % 30 == 4
        timeout = slow and elapsed == 4 and cycle % 10 == 0
        if slow and elapsed == 4:
            folders.blocked.clear()
            folders.block_duration = 11.5 if timeout else 3.7
            async with asyncio.TaskGroup() as tasks:
                blocked = tasks.create_task(self.get(controls[MUSIC], 504 if timeout else 404))
                assert await asyncio.to_thread(folders.blocked.wait, 4)
                pages = await asyncio.gather(
                    *(self.get(dest) for i, dest in enumerate(controls) if i != MUSIC)
                )
                assert not blocked.done()
                self.counts["other_directories_while_blocked"] += len(pages)
            pages.insert(MUSIC, blocked.result())
            folders.block_duration = 0
        else:
            before = self.counts["busy"] + self.counts["connection_errors"]
            if slow and elapsed == 44:
                folders.remaining = 4
                folders.delay = 2.6 if cycle % 2 else 4.4
            pages = await asyncio.gather(
                *(
                    self.get(dest, 404 if i == MUSIC and folders.denied else 200)
                    for i, dest in enumerate(controls)
                )
            )
            if slow and elapsed == 44:
                assert folders.remaining == 0
                self.counts["delayed_groups"] += 1
                self.counts["all_nine_first_attempt"] += int(
                    self.counts["busy"] + self.counts["connection_errors"] == before
                )
        for i, (name, page) in enumerate(zip(NAMES, pages, strict=True)):
            if i == MUSIC and folders.denied:
                assert ("PCP READ TIMEOUT" if timeout else "PCP ITEM UNAVAILABLE") in page.text
            else:
                assert all(f"{name}-Test_{k:02}.txt" in page.text for k in range(8))
                assert f"1 folder · {9 if i == DESKTOP else 8} files" in page.text
        folders.denied = False
        self.counts["groups"] += 1
        return pages[DESKTOP]


async def cycle(owner, reader, folders, number, slow, previous):
    assert (await owner.command("computer_info", {}))["roots"] == ["Home"]
    start = time.monotonic()
    session = await owner.command("start", dict(computer=True, ttl=300))
    base = session["url"]
    assert session["computer"] and not session["write"]
    for expired in previous:
        await reader.get(expired, 404)
    parent = link(await reader.get(base), "DIR Home")
    home = await reader.get(parent)
    controls = [link(home, "DIR " + name) for name in NAMES]
    target = controls[DESKTOP]
    first = await reader.get(target)
    assert "1 folder · 8 files" in first.text
    refresh = re.search(r'<a href="([^"]+)">REFRESH</a>', first.text)[1]
    desktop_dir = folders.home / "Desktop"
    last = None
    for elapsed in range(4, 291, 10):
        await asyncio.sleep(max(0, start + elapsed - time.monotonic()))
        current = f"Late {number} {elapsed}.txt"
        if last:
            (desktop_dir / last).unlink()
        (desktop_dir / current).write_text("NO_FILE_CONTENT", encoding="utf-8")
        original = await reader.burst(controls, folders, number, elapsed, slow)
        check = await reader.get(refresh)
        new = link(await reader.get(parent), "DIR Desktop")
        assert new != target
        reopened = await reader.get(new)
        for result in (original, check, reopened):
            assert current in result.text and (not last or last not in result.text)
        last = current
    await asyncio.sleep(max(0, start + 295 - time.monotonic()))
    assert last in (await reader.get(target)).text
    await asyncio.sleep(max(0, start + 301.6 - time.monotonic()))
    assert (await owner.command("state", {}))["session"] is None
    expired = [base, target, refresh, new]
    for dest in expired:
        await reader.get(dest, 404)
    (desktop_dir / last).unlink()
    return expired


async def run(base, patch, cycles, slow):
    folders = Folders(base, patch)
    owner = desktop.Desktop(base / "Owner")
    async with (
        relay() as url,
        owner.listen(),
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=16) as client,
    ):
        reader = Reader(url, client)
        await owner.command("set_relay", dict(relay=url))
        previous = []
        for n in range(cycles):
            previous = await cycle(owner, reader, folders, n, slow, previous)
            print(json.dumps(dict(completed=n + 1, slow=slow, responses=reader.counts)), flush=True)
    print("All sessions expired and all old links were rejected.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, default=1, metavar="1..60")
    parser.add_argument("--slow", action="store_true", help="Include blocked and delayed directory reads")
    args = parser.parse_args()
    if not 1 <= args.cycles <= 60 or not __debug__:
        parser.error("Use normal Python assertions and one to 60 cycles.")
    with TemporaryDirectory(prefix="pcp-fixture-", dir=Path(__file__).resolve().parent) as work:
        with pytest.MonkeyPatch.context() as patch:
            asyncio.run(run(Path(work), patch, args.cycles, args.slow))
