"""Exercise the folder terminal on the local listener and a loopback-only WebSocket relay."""

import asyncio
import os
import re
from contextlib import asynccontextmanager, nullcontext
from urllib.parse import quote

import httpx
import pytest
from test_desktop import assert_handoff, link, relay

from pcp import desktop, desktop_fs
from pcp.identifiers import generate_cap, generate_nonce

BOTH = pytest.mark.parametrize("transport", ["local", "relay"])
START = {"terminal": True, "ttl": 300}
PHOTO = b"\xff\xd8synthetic\x00photo"


@pytest.fixture
def folder(desktop_tree_dir, monkeypatch):
    root = desktop_tree_dir / "Selection"
    (root / "Facts").mkdir(parents=True)
    (root / "Facts" / "budget 1.txt").write_bytes(b"Draft 470\nApproved 437\n")
    (root / "report.txt").write_bytes(b"Report for the winter project\n")
    (root / "view.jpg").write_bytes(PHOTO)
    os.utime(root / "view.jpg", (1712345678, 1712345678))
    for path in (root / ".hidden.txt", root / "credentials.txt", root.parent / "outside.txt"):
        path.write_bytes(b"PRIVATE_MARKER")
    for module in (desktop, desktop_fs):
        monkeypatch.setattr(module, "local_roots", lambda: {"Home": desktop_tree_dir})
    monkeypatch.setattr(desktop_fs, "_mounts", lambda: {})
    monkeypatch.setattr(desktop_fs, "_fixed", lambda _: True)
    return root


@asynccontextmanager
async def running(folder, transport, *, write=False):
    owner = desktop.Desktop(folder.parent / "OwnerData")
    endpoint = relay() if transport == "relay" else nullcontext("local")
    async with (
        endpoint as target,
        owner.listen(),
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=10) as client,
    ):
        await owner.command("set_relay", {"relay": target})
        await owner.command("add_memory", {"text": "PRIVATE_MARKER"})
        payload = dict(START, folder=str(folder))
        if write:
            payload["write"] = True
        state = await owner.command("start", payload)
        assert state["terminal"] and state["folder"] and state["write"] is write
        assert not state["allow_note"] and not state["liveScreen"] and not state.get("computer")
        reader, base = state["url"], assert_handoff(owner, state, scope="my Freebotter terminal folder")
        assert (reader != base) is write and str(folder) not in state["prompt"]
        assert "PRIVATE_MARKER" not in state["prompt"] and "budget 1.txt" not in state["prompt"]
        for entry in (reader, base):
            assert re.fullmatch(r"http://127\.0\.0\.1:\d+/(?:desk/v2/)?[a-zA-Z0-9_-]{22}", entry)
            assert ("/desk/v2/" in entry) == (transport == "relay")
        yield owner, client, reader, base
        assert [row["text"] for row in owner.data.memories()] == ["PRIVATE_MARKER"]
        await owner.command("stop", {})
        for entry in {reader, base}:
            assert (await client.get(entry)).status_code == 404


async def view(client, address):
    assert address.startswith("http://127.0.0.1:")
    page = await client.get(address)
    assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
    assert "PCP FOLDER TERMINAL" in page.text and "ONE FOLDER" in page.text
    for forbidden in ("PRIVATE_MARKER", "PROCESSES", "/note/add/", "COMPOSE"):
        assert forbidden not in page.text
    for href in re.findall(r'href="([^"]+)"', page.text):
        assert href.startswith("http://127.0.0.1:") and "/terminal/apply/" not in href
    return page


async def follow(client, page, *steps):
    for label in steps:
        page = await view(client, link(page, label))
    return page


def command(base, text):
    return f"{base}/n/{generate_nonce()}/b/terminal/run/" + quote(text, safe="")


def plan(page):
    """Only take the exact apply and receipt paths advertised by this preview."""
    ((suffix, nonce),) = re.findall(r"GET B(/n/([\w-]{16})/b/terminal/apply/[\w-]{22})", page.text)
    assert f"GET B/receipt/{nonce}" in page.text
    return suffix, "/receipt/" + nonce


def test_folder_requires_a_separate_grant(folder):
    async def scenario():
        home = folder.parent / "OwnerData"
        owner = desktop.Desktop(home)
        async with owner.listen():
            await owner.command("set_relay", {"relay": "local"})
            payload = dict(START, folder=str(folder))
            for extra in (
                {"ttl": 301},
                {"terminal": False},
                {"write": 1},
                {"folder": str(home)},
                {"folder": str(folder / "report.txt")},
                {"computer": True},
                {"allow_note": True},
                {"memories": ["1"]},
                {"write": True, "collaborate": True},
                {"files": ["other"]},
            ):
                with pytest.raises(ValueError):
                    await owner.command("start", payload | extra)
                assert owner.share is None
            with pytest.raises(ValueError):
                await owner.command("preview", payload)

    asyncio.run(scenario())


@BOTH
def test_guest_controls_reads_and_previews_without_write(folder, transport):
    async def scenario():
        async with running(folder, transport) as (owner, client, reader, base):
            assert reader == base
            query = command(base, "cat 'Facts/budget 1.txt' | grep -i approved")
            assert (await client.head(query)).status_code == 204
            assert (await client.get(query, headers={"Purpose": "prefetch"})).status_code == 204
            assert owner.share.reads == 0
            root = await view(client, base)
            assert str(folder) not in root.text and "terminal/run/" in root.text
            files = await follow(client, root, "FILE LIST", "SORT SIZE", "TOP 3")
            assert files.text.index("report.txt") < files.text.index("view.jpg")
            assert all(name not in files.text for name in ("outside.txt", ".hidden.txt", "credentials.txt"))
            prompt = await follow(client, root, "COMMAND LINE")
            listing = await follow(client, prompt, "START ls", "RUN")
            assert "report.txt" in listing.text
            text = await follow(client, prompt, "LETTER p", "LETTER x", "UNDO", "RESUME")
            current = await follow(client, text, "LETTER w", "LETTER d", "RUN")
            assert "COMMAND pwd" in current.text and "./" in current.text
            result = await view(client, query)
            assert "Approved 437" in result.text and "Draft 470" not in result.text
            for cmd in ("unknown", "cat ../outside.txt"):
                assert "COMMAND REJECTED" in (await view(client, command(base, cmd))).text
            draft = await view(client, command(base, "mkdir Archive"))
            photos = await follow(client, root, "COPY BY MONTH")
            assert "CREATE FOLDER Archive" in draft.text and "2024-04/view.jpg" in photos.text
            assert all("/terminal/apply/" not in p.text for p in (root, draft, photos))
            assert not (folder / "Archive").exists() and not (folder / "2024-04").exists()
            fake = f"/n/{generate_nonce()}/b/terminal/apply/{generate_cap()}"
            assert (await client.get(base + fake)).status_code == 404
            assert owner.share.public()["activity"]

    asyncio.run(scenario())


@BOTH
def test_writer_applies_exact_plan_once_and_keeps_receipt_private(folder, transport):
    async def scenario():
        async with running(folder, transport, write=True) as (owner, client, reader, base):
            writer = await view(client, base)
            guest = await view(client, reader)
            assert "Write enabled" in writer.text and base not in guest.text
            for root in (writer, guest):
                assert "Open COMMAND LINE" in root.text and "Use LARGEST FILES" in root.text
                assert "No system shell" in root.text
                assert root.text.index("Open COMMAND LINE") < root.text.index("/b/terminal/run/")
            assert "Nothing can be saved through this link." in guest.text
            assert "Check each destination" in writer.text and "Check each destination" not in guest.text
            target = folder / "New folder"
            request = "mkdir 'New folder'"
            preview = await view(client, command(base, request))
            apply, receipt = plan(preview)
            readonly = await view(client, command(reader, request))
            assert "/terminal/apply/" not in readonly.text and base not in readonly.text
            assert len(owner.share.writer.plans) == 1
            assert (await client.get(reader + apply)).status_code == 404
            assert (await client.head(base + apply)).status_code == 204
            assert (await client.get(base + apply, headers={"User-Agent": "Slackbot"})).status_code == 204
            assert (await client.get(base + apply + "?extra=1")).status_code == 400
            assert (
                await client.get(base + apply, headers={"Sec-Fetch-Site": "cross-site"})
            ).status_code == 403
            assert (await client.get(base + receipt)).status_code == 404
            assert not target.exists()
            results = await asyncio.gather(client.get(base + apply), client.get(base + apply))
            assert {r.json()["code"] for r in results} == {"PLAN_APPLIED", "ALREADY_APPLIED"}
            assert all(r.status_code == 200 and r.json()["saved"] for r in results)
            assert target.is_dir()
            proof = await client.get(base + receipt)
            assert proof.json() == dict(results[0].json(), code="RECEIPT")
            assert proof.json()["state"] == "v1" and "New folder" in proof.json()["result"]
            assert (await client.get(reader + receipt)).status_code == 404
            fresh = apply.replace(receipt.split("/")[-1], generate_nonce())
            assert (await client.get(base + fresh)).status_code == 409
            changed = apply.rsplit("/", 1)[0] + "/" + generate_cap()
            assert (await client.get(base + changed)).json()["code"] == "NONCE_REUSE"
            for path in ("note/add/ignored", "terminal/other/test", "files/find/report.txt"):
                assert (await client.get(f"{base}/n/{generate_nonce()}/b/{path}")).status_code == 404
            assert (await client.get(base + "/write/" + generate_nonce())).status_code == 404
            with pytest.raises(ValueError):
                await owner.command("review_note", {"draft": "ignored"})
            state = owner.share.public()
            assert state["writes"] == 1 and not state["saved"]

    asyncio.run(scenario())


@BOTH
def test_stale_command_refused_then_photo_plan_verified(folder, transport):
    async def scenario():
        async with running(folder, transport, write=True) as (owner, client, reader, base):
            for cmd in ("cat credentials.txt", "cat .hidden.txt"):
                assert "COMMAND REJECTED" in (await view(client, command(base, cmd))).text
            preview = await view(client, command(base, "cp report.txt backup.txt"))
            apply, receipt = plan(preview)
            source = folder / "report.txt"
            source.write_bytes(b"Another version")
            for path in (apply, apply, receipt):
                result = await client.get(base + path)
                assert result.status_code == 409 and not result.json()["saved"]
            assert not (folder / "backup.txt").exists()
            root = await view(client, base)
            photos = await follow(client, root, "COPY BY MONTH")
            apply, receipt = plan(photos)
            assert "2024-04/view.jpg" in photos.text and not (folder / "2024-04").exists()
            result = await client.get(base + apply)
            assert result.json()["code"] == "PLAN_APPLIED"
            assert "Copied 1 photo" in result.json()["result"]
            assert (folder / "view.jpg").read_bytes() == (folder / "2024-04/view.jpg").read_bytes() == PHOTO
            assert (await client.get(base + receipt)).json() == dict(result.json(), code="RECEIPT")
            assert (await client.get(reader + receipt)).status_code == 404
            assert owner.share.public()["writes"] == 1

    asyncio.run(scenario())


def test_terminal_copy_quota_covers_repeated_commands_and_photo_groups(folder, monkeypatch):
    from pcp import desktop_shell

    monkeypatch.setattr(desktop_shell, "MAX_TOTAL", len(PHOTO))

    async def scenario():
        async with running(folder, "local", write=True) as (_, client, _, base):
            preview = await view(client, command(base, "cp view.jpg fresh.jpg"))
            apply, _ = plan(preview)
            assert (await client.get(base + apply)).json()["code"] == "PLAN_APPLIED"
            assert (await client.get(base + apply)).json()["code"] == "ALREADY_APPLIED"
            assert (folder / "fresh.jpg").read_bytes() == PHOTO
            photos = await follow(client, await view(client, base), "COPY BY MONTH")
            action, _ = plan(photos)
            assert (await client.get(base + action)).json()["code"] == "SESSION_COPY_LIMIT"
            assert not (folder / "2024-04").exists()

    asyncio.run(scenario())
