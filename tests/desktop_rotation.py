"""Opt-in real-clock tests of memory across independent links, chats and restarts.

Uses one throwaway profile, a loopback-only relay and the specified trusted
owner binary. Every cycle closes the app, restarts the binary and reopens the
same synthetic project. No external accounts or user files are involved.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import httpx
from test_desktop import link, relay, sidecar
from test_desktop_session import named, nonce, target

ROOT = Path(__file__).resolve().parents[1]
A = "Training at the bakery in Albion. Event BG-7A. See note.3."
B = "Bicycle workshop in Leipzig. Event CY-8B. See note.3."
JUNCTION = "Both events meet on Friday. The coordinator will send the final lists."
RIGHT = "Bicycles for CY-8B: helmets and lights. Cycling participant list due Friday."


def left(value):
    return f"Ingredients for BG-7A: almonds, berries and apricots. Workshop participant list due Friday. Approved {value} Euro."


async def seed(send):
    await send("add_memory", text="PRIVATE_QA personal")
    project = await send("create_project", name="Continuity")
    texts = [A, B, JUNCTION, left(421), RIGHT, *[f"Archive {n} · scheduling SYS-{n}" for n in range(24)]]
    ids = [await send("add_memory", text=t) for t in texts]
    await send("add_memory", text="PRIVATE_QA same project")
    return project, ids


async def verified_write(client, writer, dest, n, expected):
    """A missing HTTP reply is an unknown outcome. Check the original nonce."""
    assert writer.startswith("http://127.0.0.1:") and dest.startswith(writer + "/n/" + n + "/b/note/")
    result = None
    try:
        response = await client.get(dest)
    except httpx.TransportError:
        print("Lost write response. Checking the receipt.", flush=True)
    else:
        assert response.status_code in (200, 503), response.status_code
        if response.status_code == 200:
            result = response.json()
            assert result["saved"] and result["note"] == expected
        else:
            print("HTTP 503. Checking the receipt.", flush=True)
    for query in range(3):
        if query:
            await asyncio.sleep(2.1)
        try:
            reply = await client.get(writer + "/receipt/" + n)
        except httpx.TransportError:
            continue
        if reply.status_code in (429, 503, 504):
            continue
        assert reply.status_code == 200, ("unconfirmed receipt", reply.status_code)
        proof = reply.json()
        assert proof["saved"] and proof["code"] == "RECEIPT"
        assert proof["note"] == expected and proof["id"]
        assert proof["evidence"]["sha256"] == hashlib.sha256(expected.encode()).hexdigest()
        if result is not None:
            assert all(result[field] == proof[field] for field in ("state", "id", "target", "evidence"))
        else:
            print("Verified from the original receipt without resubmitting.", flush=True)
        return proof
    raise AssertionError("Write outcome unverified. No second write attempted.")


async def run(binary, durations, home):
    version = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text("utf-8"))["version"]
    total = 0
    latest = None
    amount = 421
    prior = []
    # Real minutes separate checks. Explicitly close the synthetic reader's
    # sockets before they sit idle. Otherwise Windows can log WinError 10054
    # on shutdown of a stale pooled connection even after successful reads.
    async with (
        relay() as url,
        httpx.AsyncClient(
            headers={"Connection": "close"}, follow_redirects=False, trust_env=False, timeout=18
        ) as c,
    ):
        assert url.startswith("http://127.0.0.1:")

        async def read(dest, status=200):
            assert dest.startswith(url + "/desk/")
            page = await c.get(dest)
            assert page.status_code == status, (status, page.status_code)
            assert "PRIVATE_QA" not in page.text and "no-store" in page.headers["cache-control"]
            return page

        for cycle, minutes in enumerate(durations):
            ttl = minutes * 60
            boot = time.monotonic()
            async with sidecar(home, executable=binary) as send:
                await send("set_relay", relay=url)
                print(
                    f"Cycle {cycle + 1} · {minutes} min · service ready in {time.monotonic() - boot:.2f}s",
                    flush=True,
                )
                await send("acknowledge_safety", accepted=True, version=version)
                if cycle == 0:
                    project, ids = await seed(send)
                else:
                    await send("select_project", id=project["id"])
                data = await send("state")
                assert len(data["memories"]) == len(ids) + 1 + total
                assert next(r["text"] for r in data["memories"] if r["id"] == "4") == left(amount)
                if latest:
                    assert data["memories"][0] == latest
                for expired in prior:
                    await read(expired, 404)
                collaborative = cycle % 2 == 1
                start = time.monotonic()
                share = await send(
                    "start",
                    project_id=project["id"],
                    ttl=ttl,
                    write=True,
                    collaborate=collaborative,
                    memories=ids,
                )
                reader, writer = share["url"], share["prompt"].splitlines()[-1]
                assert reader != writer and reader not in prior and writer not in prior
                root = await read(writer)
                listing = await read(link(root, "AGENT MEMORY"))
                next_page = named(listing, "NEXT")
                first = await read(named(root, "MEMORY 1"))
                other = await read(named(root, "MEMORY 2"))
                one, two = named(first, "RELATED 1"), named(other, "RELATED 1")
                assert one != two
                times = [2, *range(min(120, ttl // 2), ttl - 40, 300), ttl - 35]
                for sequence, elapsed in enumerate(times):
                    await asyncio.sleep(max(0, start + elapsed - time.monotonic()))
                    x, y = await asyncio.gather(read(one), read(two))
                    assert all("AGENT MEMORY · note.3" in p.text for p in (x, y))
                    assert "RELATED 1 │ note.4" in x.text and "RELATED 1 │ note.5" in y.text
                    record = await read(named(x, "RELATED 1"))
                    assert left(amount) in record.text
                    handle = target(record, "note")
                    amount += 1
                    n = nonce(record)
                    edit = f"/n/{n}/b/note/update/{handle}/" + quote(left(amount), safe="")
                    await read(reader + edit, 404)
                    receipt = writer + "/receipt/" + n
                    reply = await verified_write(c, writer, writer + edit, n, left(amount))
                    assert reply["saved"] and reply["id"] == "4"
                    assert (await read(writer + edit)).json()["code"] == "ALREADY_APPLIED"
                    stale = edit.replace(n, reply["next_nonce"], 1)
                    await read(writer + stale, 409)
                    await read(reader + "/receipt/" + n, 404)
                    fresh = await read(named(record, "REFRESH"))
                    assert left(amount) in fresh.text
                    assert "RESTART LIST" in (await read(next_page)).text
                    values = await read(named(fresh, "CHECK VALUES"))
                    assert f'"{amount}"' in values.text.replace("&quot;", '"')
                    await asyncio.sleep(2.15)
                    note = f"New marker {cycle}-{sequence} with code ZB-{amount}."
                    write = (
                        writer + "/n/" + nonce(fresh) + "/b/note/remember/decision/" + quote(note, safe="")
                    )
                    added = await verified_write(c, writer, write, nonce(fresh), note)
                    assert added["saved"] and added["note"] == note
                    assert (await read(write)).json()["code"] == "ALREADY_APPLIED"
                    latest = dict(id=added["id"], text=note)
                    total += 1
                    assert note in (await read(writer)).text
                    assert (note in (await read(reader)).text) == collaborative
                    assert (await read(reader)).text.find("NONCE:") == -1
                    print(
                        f"Cycle {cycle + 1} · {elapsed}s · stable trails, stale edit blocked, retry verified · collaboration {collaborative}",
                        flush=True,
                    )
                await asyncio.sleep(max(0, start + ttl + 1.5 - time.monotonic()))
                prior = [reader, writer, receipt, one, write]
                for expired in prior:
                    await read(expired, 404)
                assert (await send("state"))["session"] is None
                # A fresh chat receives exactly one explicitly selected result.
                session = await send("start", project_id=project["id"], memories=[latest["id"]], ttl=300)
                new = await read(session["url"])
                detail = await read(named(new, "MEMORY 1"))
                assert note in detail.text and A not in detail.text and B not in detail.text
                await send("stop")
                await read(session["url"], 404)
                await send("select_project", id=None)
                assert (await send("state"))["memories"] == [dict(id="1", text="PRIVATE_QA personal")]
                print(f"Cycle {cycle + 1} · expiry, fresh reader, stop and project isolation OK", flush=True)
    print(f"PASS · {len(durations)} launches · {total} updates and {total} new decisions", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=Path, required=True)
    parser.add_argument("--minutes", type=int, choices=[5, 15, 30, 60], default=5)
    parser.add_argument("--cycles", type=int, choices=range(1, 7), default=2)
    parser.add_argument(
        "--sequence",
        type=int,
        nargs="+",
        choices=(5, 15, 30, 60),
        help="Up to six session lengths in minutes, overriding --minutes and --cycles.",
    )
    args = parser.parse_args()
    if args.sequence and len(args.sequence) > 6:
        parser.error("Use up to six session lengths.")
    durations = args.sequence or [args.minutes] * args.cycles
    with TemporaryDirectory() as work:
        asyncio.run(
            run(args.owner.resolve(strict=True), durations, Path(work).resolve(strict=True) / "private")
        )
