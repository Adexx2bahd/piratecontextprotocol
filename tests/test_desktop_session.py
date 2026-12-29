"""GET-only session writer and search, always with an isolated synthetic computer."""

import asyncio
import re
from contextlib import asynccontextmanager, nullcontext
from urllib.parse import quote

import httpx
import pytest
from test_desktop import assert_handoff, link, relay

from pcp import desktop
from pcp.identifiers import generate_nonce

BOTH = pytest.mark.parametrize("transport", ["local", "relay"])


@asynccontextmanager
async def share(folder, transport, worker, **settings):
    endpoint = relay() if transport == "relay" else nullcontext(transport)
    async with endpoint as url, worker.listen(), httpx.AsyncClient(trust_env=False, timeout=12) as client:
        await worker.command("set_relay", {"relay": url})
        if settings.get("computer"):
            scope = await worker.command("computer_info", {})
            assert scope["roots"] == ["Demo"]
        state = await worker.command("start", {"write": True, "ttl": 300, **settings})
        reader = state["url"]
        writer = assert_handoff(worker, state)
        assert writer != reader and state["write"] and not state["allow_note"]
        if transport == "relay":
            assert "/desk/v2/" in writer
        yield client, reader, writer
        await worker.command("stop", {})
        assert (await client.get(reader)).status_code == 404
        assert (await client.get(writer)).status_code == 404


def nonce(page):
    assert page.status_code == 200
    return re.search(r"NONCE: ([a-zA-Z0-9_-]{16})", page.text)[1]


def target(page, kind):
    return re.search(rf"TARGET {kind} ([a-zA-Z0-9_-]{{22}})", page.text)[1]


def named(page, label):
    assert page.status_code == 200
    return re.search(rf'<a href="([^"]+)">{re.escape(label)}</a>', page.text)[1]


async def commit(client, base, key, program, expected):
    url = base + "/n/" + key + "/b/" + program
    result = await client.get(url)
    assert result.status_code == 200, result.status_code
    proof = result.json()
    assert proof["saved"] and proof["code"] == expected
    return proof


@BOTH
def test_grant_reusable_and_receipts_bound_to_exact_intent(desktop_tree_dir, transport):
    async def scenario():
        owner = desktop.Desktop(desktop_tree_dir / "workspace")
        async with share(desktop_tree_dir, transport, owner) as (c, reader, writer):
            page = await c.get(writer)
            first = nonce(page)
            assert (
                "NONCE:" not in (await c.get(reader)).text and "/note/add/" not in (await c.get(reader)).text
            )
            path = f"/n/{first}/b/note/add/Erfolgreich%21"
            a = writer + path
            assert (await c.head(a)).status_code == 204
            assert (await c.get(a, headers={"Sec-Purpose": "prefetch"})).status_code == 204
            assert (await c.post(a)).status_code == 405
            assert (await c.get(reader + path)).status_code == 404
            assert not owner.data.memories()
            one, repeated = await asyncio.gather(c.get(a), c.get(a))
            assert {one.json()["code"], repeated.json()["code"]} == {"NOTE_CREATED", "ALREADY_APPLIED"}
            assert (await c.get(a + "x")).status_code == 409
            two = await commit(c, writer, one.json()["next_nonce"], "note/add/Next", "NOTE_CREATED")
            update = await commit(
                c, writer, two["next_nonce"], f"note/update/{two['target']}/Edited", "NOTE_UPDATED"
            )
            assert update["id"] == two["id"] == "2"
            receipt = "/receipt/" + first
            assert (await c.get(writer + receipt)).json()["note"] == "Erfolgreich!"
            assert (await c.get(reader + receipt)).status_code == 404
            assert owner.data.memories() == [
                {"id": "2", "text": "Edited"},
                {"id": "1", "text": "Erfolgreich!"},
            ]
            assert (await owner.command("state", {"brief": True}))["session"]["writes"] == 3
            assert writer in owner.share.prompt()
        assert (await owner.command("state", {}))["session"] is None

    asyncio.run(scenario())


async def exercise_computer(root, owner, transport):
    (root / "2084.txt").write_text("filename result", encoding="utf-8")
    (root / "Plan.md").write_text("Line one\nProject 2084", encoding="utf-8")
    async with share(root, transport, owner, computer=True) as (c, reader, writer):
        page = await c.get(reader)
        menu = await c.get(named(page, "SEARCH"))
        for digit in "2084":
            menu = await c.get(named(menu, "DIGIT " + digit))
        assert "QUERY [2084]" in menu.text
        by_links = await c.get(named(menu, "SEARCH BOTH"))
        template = re.search(r"Both: B(/n/[^/]+/b/files/find/)\{text\}", page.text)[1]
        by_get = await c.get(reader + template + "2084")
        for result in (by_links, by_get):
            assert "FILE Demo/2084.txt" in result.text
            assert "FILE Demo/Plan.md · line 2" in result.text
        home = await c.get(link(await c.get(writer), "DIR Demo"))
        key = target(home, "folder")
        assert "TARGET" not in (await c.get(link(page, "DIR Demo"))).text
        created = await commit(c, writer, nonce(home), "files/mkdir/" + key + "/Out", "FOLDER_CREATED")
        doc = await commit(
            c,
            writer,
            created["next_nonce"],
            f"files/create/{created['target']}/result.txt/Approved%20437",
            "FILE_CREATED",
        )
        changed = await commit(
            c, writer, doc["next_nonce"], f"files/append/{doc['target']}/%0A2084", "FILE_UPDATED"
        )
        assert (root / "Out" / "result.txt").read_text() == "Approved 437\n2084"
        assert (await c.get(writer + "/receipt/" + doc["next_nonce"])).json()["target"] == changed["target"]
        assert (
            await c.get(writer + f"/n/{generate_nonce()}/b/files/replace/{doc['target']}/stale")
        ).status_code == 409
        note = await commit(c, writer, changed["next_nonce"], "note/add/One", "NOTE_CREATED")
        # A separate request after the first successful note must remain writable.
        await commit(c, writer, note["next_nonce"], "note/add/Two", "NOTE_CREATED")
        assert len(owner.data.memories()) == 2
        assert owner.share.public()["writes"] == 5
        assert not owner.share.public()["allow_note"]


@BOTH
def test_combined_search_and_write(desktop_tree_dir, monkeypatch, transport):
    root = desktop_tree_dir / "test"
    root.mkdir()
    monkeypatch.setattr(desktop, "local_roots", lambda: {"Demo": root})
    asyncio.run(exercise_computer(root, desktop.Desktop(desktop_tree_dir / "owner"), transport))


@BOTH
def test_only_selected_files_and_notes_can_be_changed(desktop_tree_dir, transport):
    async def scenario():
        owner = desktop.Desktop(desktop_tree_dir / "workspace")
        selected = desktop_tree_dir / "Fjord.txt"
        selected.write_text("Old", encoding="utf-8")
        other = desktop_tree_dir / "other.txt"
        other.write_text("Private", encoding="utf-8")
        files = await owner.command("select_files", {"paths": [str(selected), str(other)]})
        memory = await owner.command("add_memory", {"text": "Original"})
        async with share(desktop_tree_dir, transport, owner, files=[files[0]["id"]], memories=[memory]) as (
            c,
            reader,
            writer,
        ):
            root = await c.get(writer)
            files_page = await c.get(link(root, "FILES"))
            item = await c.get(link(files_page, "FILE Fjord.txt"))
            key = target(item, "file")
            program = f"/n/{nonce(item)}/b/files/replace/{key}/" + quote("New\n2084 €", safe="")
            assert (await c.get(reader + program)).status_code == 404
            assert (await c.get(writer + program)).json()["code"] == "FILE_UPDATED"
            assert (await c.get(writer + program)).json()["code"] == "ALREADY_APPLIED"
            assert selected.read_text(encoding="utf-8") == "New\n2084 €"
            refreshed = await c.get(link(files_page, "FILE Fjord.txt"))
            new_key = target(refreshed, "file")
            selected.write_text("changed outside", encoding="utf-8")
            assert (await c.get(writer + f"/n/{generate_nonce()}/b/files/clear/{new_key}")).status_code == 409
            assert selected.read_text() == "changed outside" and other.read_text() == "Private"
            listing = await c.get(link(root, "AGENT MEMORY"))
            note = await c.get(link(listing, "Read note."))
            await commit(
                c, writer, nonce(note), "note/update/" + target(note, "note") + "/Updated", "NOTE_UPDATED"
            )
            assert owner.data.memories()[0]["text"] == "Updated"

    asyncio.run(scenario())
