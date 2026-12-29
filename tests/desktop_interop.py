"""Opt-in local cross-version test of an extracted Desktop owner.

Use trusted executables from the builds under test. Run with a matching or
different version of pcp.desktop_relay in PYTHONPATH. All requests stay on
loopback and cover only the synthetic selection prepared here.
"""

import argparse
import asyncio
import json
import re
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import httpx
from test_desktop import relay, sidecar

from pcp import desktop_relay


def actions(page, base):
    assert page.status_code == 200
    assert "PRIVATE_QA" not in page.text
    items = {
        unescape(label).partition(" · ")[0]: unescape(url)
        for url, label in re.findall(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>([^<]+)</a>', page.text)
    }
    for number, label in re.findall(r"^OPEN (\d+) │ ([^<\n]+)", page.text, re.M):
        if "OPEN " + number in items:
            items[unescape(label).partition(" · ")[0]] = items["OPEN " + number]
    assert all(url == base or url.startswith(base + "/") for url in items.values())
    return items


async def run(executable, version, tmp):
    original = tmp / "Example.txt"
    original.write_bytes(b"First file 812")
    old_owner = version == "0.6.3"
    old_relay = not hasattr(desktop_relay, "MEMORY_PROTOCOL")
    async with (
        sidecar(tmp / "data", executable=executable) as send,
        relay() as origin,
        httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=12) as client,
    ):
        assert origin.startswith("http://127.0.0.1:")
        await send("set_relay", relay=origin)
        await send("acknowledge_safety", accepted=True, version=version)
        first = await send("add_memory", text="Case AX-92. Refer to note.2.")
        second = await send("add_memory", text="Case AX-92. Approved at 437 Euro.")
        await send("add_memory", text="PRIVATE_QA")
        (file,) = await send("select_files", paths=[str(original)])
        for write in (False, True):
            session = await send("start", memories=[first, second], files=[file["id"]], ttl=300, write=write)
            reader = session["url"]
            base = session["prompt"].splitlines()[-1]
            assert base.startswith(origin + ("/desk/v2/" if write else "/desk/v1/"))
            assert (reader != base) == write

            async def visit(page, action):
                address = actions(page, base)[action]
                response = await client.get(address)
                assert response.status_code == 200, (action, response.status_code)
                return response

            entry = await client.get(base)
            assert "AX-92" in entry.text and ("NONCE:" in entry.text) == write
            assert ("/memory/find/" in entry.text) == (not old_owner and not old_relay)
            listing = await visit(entry, "AGENT MEMORY")
            detail = await visit(listing, "Read note." + first)
            assert "Refer to note.2." in detail.text
            if not old_owner:
                assert "Approved at 437" in (await visit(detail, "RELATED 1")).text
            text = await visit(await visit(entry, "FILES"), "FILE Example.txt")
            assert "First file 812" in text.text
            assert (await visit(text, "DOWNLOAD")).content == original.read_bytes()
            if write:
                n = re.search(r"NONCE: ([a-zA-Z0-9_-]{16})", entry.text)[1]
                phrase = "New memory, checked on Friday."
                operation = f"/n/{n}/b/note/add/" + quote(phrase, safe="")
                assert (await client.get(reader + operation)).status_code == 404
                assert (await client.get(base + operation)).json()["saved"]
                proof = (await client.get(base + "/receipt/" + n)).json()
                assert proof["note"] == phrase and proof["code"] == "RECEIPT"
                assert bool(proof.get("evidence")) == (not old_owner and not old_relay)
                assert (await client.get(base + operation)).json()["code"] == "ALREADY_APPLIED"
                await asyncio.sleep(2.1)
                page = await client.get(base)
                for label in [
                    "COMPOSE",
                    "CUSTOM WORD",
                    "LETTER E",
                    "LETTER r",
                    "LETTER f",
                    "LETTER o",
                    "LETTER l",
                    "LETTER g",
                    "PREVIEW EXACT",
                    "SAVE NOTE",
                    "CONFIRM SAVE",
                    "RECEIPT",
                ]:
                    page = await visit(page, label)
                assert page.json()["note"] == "Erfolg"
                readonly = await client.get(reader)
                assert (
                    phrase not in readonly.text
                    and "Erfolg" not in readonly.text
                    and "NONCE:" not in readonly.text
                )
                assert (await client.get(reader + "/receipt/" + n)).status_code == 404
            await send("stop")
            assert (await client.get(reader)).status_code == 404
            assert (await client.get(base)).status_code == 404
        assert len((await send("state"))["memories"]) == 5
        print(
            "Owner",
            version,
            "· relay",
            "0.6.3" if old_relay else "current",
            "· reader, file, GET, composer, receipt, retry, stop OK",
        )


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=Path, required=True)
    parser.add_argument(
        "--version", default=json.loads((root / "desktop/src-tauri/tauri.conf.json").read_text())["version"]
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="pcp-fixture-", dir=root / "desktop") as work:
        asyncio.run(run(args.owner.resolve(strict=True), args.version, Path(work)))
