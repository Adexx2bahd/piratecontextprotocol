"""Opt-in wall-clock tests of the packaged Desktop owner and a loopback relay.

Run python tests/desktop_lifetime.py --owner PATH [--full] from the checkout.
Uses fresh profiles, fake notes and a private copy. No public shares or OS capture.
"""

import argparse
import asyncio
import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from test_desktop import link, relay, sidecar

ROOT = Path(__file__).resolve().parents[1]


async def exercise(owner, folder, target, minutes, write):
    ttl = minutes * 60
    tag = ("write" if write else "local" if target == "local" else "relay") + str(minutes)
    home = folder / tag
    home.mkdir()
    original = home / "Archived.md"
    original.write_bytes(b"Synthetic file 437")
    assert target == "local" or target.startswith("http://127.0.0.1:")
    async with (
        sidecar(home / "data", executable=owner) as send,
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=12) as client,
    ):
        await send("set_relay", relay=target)
        version = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text("utf-8"))["version"]
        await send("acknowledge_safety", accepted=True, version=version)
        project = await send("create_project", name="Duration " + tag)
        note = await send("add_memory", text="Initial " + tag)
        (upload,) = await send("add_uploads", paths=[str(original)])
        original.write_bytes(b"Unshared later change")
        start = time.monotonic()
        selection = dict(project_id=project["id"], memories=[note])
        share = await send(
            "start", **selection, files=[upload["id"]], ttl=ttl, write=write, collaborate=write
        )
        reader, writer = share["url"], share["prompt"].splitlines()[-1]
        assert all(address.startswith("http://127.0.0.1:") for address in (reader, writer))
        assert (reader != writer) == write
        assert abs(share["expires"] - time.time() - ttl) < 4
        first = await client.get(reader)
        assert first.status_code == 200 and tag in first.text and "NONCE:" not in first.text
        refresh = re.search(r'<a href="([^"]+)">REFRESH</a>', first.text)[1]
        assert refresh.startswith(reader + "/")
        directory = link(first, "FILES")
        file = link(await client.get(directory), "FILE Archived.md")
        download = link(await client.get(file), "DOWNLOAD")
        assert (await client.get(download)).content == b"Synthetic file 437"
        links = [reader, refresh, file, download]
        if write:
            page = await client.get(writer)
            nonce = re.search(r"NONCE: ([a-zA-Z0-9_-]{16})", page.text)[1]
            save = writer + "/n/" + nonce + "/b/note/add/Final%20437"
            receipt = writer + "/receipt/" + nonce
            assert (await client.get(save)).json()["saved"]
            assert (await client.get(reader + "/receipt/" + nonce)).status_code == 404
            links.extend([save, receipt, writer])
        for elapsed in [63, *range(300, ttl - 5, 300), ttl - 5]:
            await asyncio.sleep(max(0, start + elapsed - time.monotonic()))
            sent_at = round(time.monotonic() - start, 2)
            page = await client.get(refresh)
            assert page.status_code == 200 and tag in page.text and "NONCE:" not in page.text, (
                tag,
                "refresh",
                elapsed,
                sent_at,
                round(time.monotonic() - start, 2),
                page.status_code,
            )
            blob = await client.get(download)
            assert blob.status_code == 200 and blob.content == b"Synthetic file 437", (
                tag,
                "download",
                elapsed,
                sent_at,
                round(time.monotonic() - start, 2),
                blob.status_code,
            )
            if write:
                assert "Final 437" in page.text
                assert (await client.get(receipt)).json()["note"] == "Final 437"
                assert (await client.get(save)).json()["code"] == "ALREADY_APPLIED"
            print(tag, "active at", sent_at, "seconds", flush=True)
        await asyncio.sleep(max(0, start + ttl + 1.5 - time.monotonic()))
        for address in links:
            assert (await client.get(address)).status_code == 404
        state = await send("state")
        assert state["session"] is None and len(state["memories"]) == 1 + int(write)
        fresh = await send("start", **selection, ttl=300)
        assert fresh["url"].startswith("http://127.0.0.1:") and fresh["url"] != reader
        assert (await client.get(reader)).status_code == 404
        assert (await client.get(fresh["url"])).status_code == 200
        await send("stop")
        assert (await client.get(fresh["url"])).status_code == 404
        print(tag, "passed expiry, reissue and stop", flush=True)


async def main(owner, full):
    with TemporaryDirectory(prefix="pcp-fixture-", dir=ROOT) as temp:
        async with relay() as url:
            cases = [("local", 5, False), (url, 5, True)]
            if full:
                cases += [(url, 15, False), (url, 30, False), ("local", 60, False), (url, 60, True)]
            # Let every duration finish even when a sibling fails during
            # teardown. Still fail the run if any case missed a check.
            results = await asyncio.gather(
                *(exercise(owner, Path(temp), *case) for case in cases), return_exceptions=True
            )
            failures = [e for e in results if isinstance(e, Exception)]
            if failures:
                raise ExceptionGroup("Desktop lifetime checks failed", failures)
            assert all(value is None for value in results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=Path, required=True, help="Trusted, extracted pcp-owner executable")
    parser.add_argument("--full", action="store_true", help="Also test 15, 30 and 60 minute shares")
    args = parser.parse_args()
    asyncio.run(main(args.owner.resolve(strict=True), args.full))
