"""Two independent web readers use one session's read and write roles over loopback."""

import asyncio
from unittest.mock import Mock

import httpx
import pytest
from test_desktop import link
from test_desktop_session import BOTH, commit, named, nonce, share, target

from pcp.desktop import Desktop
from pcp.desktop_write import SessionWriter
from pcp.identifiers import generate_nonce


def test_unverified_writes_never_enter_a_collaborative_selection(desktop_tree_dir, monkeypatch):
    data = Desktop(desktop_tree_dir / "owner").data
    old = data.add_memory("Earlier")
    selected = {old: "Earlier"}
    with pytest.raises(ValueError):
        SessionWriter(data, selected, None, lambda: True, collaborate="true")
    writer = SessionWriter(data, selected, None, lambda: True, collaborate=True)
    monkeypatch.setattr(data, "verify_memory", Mock(return_value=False))
    key = writer.target("mem_" + old)[1]
    for program in ("note/add/Unverified", f"note/update/{key}/Changed"):
        response = writer.execute(generate_nonce(), program)
        assert response["status"] == 503 and response["note"] is None
        assert selected == {old: "Earlier"}
    assert writer.state == 0 and writer.saved is None


@BOTH
@pytest.mark.parametrize("enabled", [False, True])
def test_refresh_publishes_only_verified_new_notes_when_enabled(desktop_tree_dir, transport, enabled):
    async def scenario():
        owner = Desktop(desktop_tree_dir / "owner")
        await owner.command("add_memory", {"text": "Personal-only canary"})
        project = await owner.command("create_project", {"name": "Fjord"})
        visible = await owner.command("add_memory", {"text": "Proposal"})
        await owner.command("add_memory", {"text": "Unselected canary"})
        args = {"project_id": project["id"], "memories": [visible]}
        if enabled:
            args["collaborate"] = True
        async with (
            share(desktop_tree_dir, transport, owner, **args) as (first, reader, writer),
            httpx.AsyncClient(trust_env=False) as second,
        ):
            assert reader.startswith("http://127.0.0.1:") and writer.startswith("http://127.0.0.1:")
            prompt = owner.share.public()["prompt"]
            scope = "this Freebotter workspace as editor" if enabled else "my Freebotter project"
            assert scope in prompt.splitlines()[0]
            assert all(private not in prompt for private in ("Fjord", "canary", "Proposal"))
            initial = await second.get(reader)
            assert "Proposal" in initial.text and "canary" not in initial.text
            assert ("COLLABORATION" in initial.text) == enabled
            assert owner.share.public().get("collaborate", False) == enabled
            refresh = named(initial, "REFRESH")
            grant = await first.get(writer)
            assert ("As reviewer" in initial.text) == enabled and "As editor" not in initial.text
            assert ("As editor" in grant.text) == enabled and "As reviewer" not in grant.text
            assert ("On conflict, reread" in grant.text) == enabled
            key = nonce(grant)
            saved = await commit(first, writer, key, "note/add/Approved%20437", "NOTE_CREATED")
            assert saved["id"] == "3"
            assert (await second.get(f"{reader}/receipt/{key}")).status_code == 404
            assert (await second.get(f"{reader}/n/{key}/b/note/add/Other")).status_code == 404
            answers = await asyncio.gather(first.get(refresh), second.get(refresh))
            for root in answers:
                assert root.status_code == 200 and "canary" not in root.text
                assert ("Approved 437" in root.text) == enabled
                assert ("COLLABORATION · STATE v1" in root.text) == enabled
                assert "TARGET " not in root.text and writer not in root.text
            updated = await commit(
                second, writer, saved["next_nonce"], f"note/update/{saved['target']}/Revised", "NOTE_UPDATED"
            )
            assert updated["id"] == saved["id"]
            replay = await first.get(f"{writer}/n/{key}/b/note/add/Approved%20437")
            assert replay.json()["code"] == "ALREADY_APPLIED"
            refreshed = await second.get(refresh)
            listing = await second.get(link(refreshed, "AGENT MEMORY"))
            assert ("Revised" in listing.text) == enabled and "Approved 437" not in listing.text
            if enabled:
                detail = await second.get(link(listing, "Read note.3"))
                assert "Revised" in detail.text and "TARGET " not in detail.text
            assert owner.share.public()["writes"] == 2
        assert owner.data.memories()[0] == {"id": "3", "text": "Revised"}
        await owner.command("select_project", {"id": None})
        assert owner.data.memories() == [{"id": "1", "text": "Personal-only canary"}]

    asyncio.run(scenario())


@BOTH
@pytest.mark.parametrize("count", [0, 5])
def test_refresh_surfaces_latest_note_even_beyond_initial_excerpt(desktop_tree_dir, transport, count):
    async def scenario():
        owner = Desktop(desktop_tree_dir / "owner")
        notes = [await owner.command("add_memory", {"text": f"Selected {i}"}) for i in range(count)]
        await owner.command("add_memory", {"text": "Outside the share"})
        async with share(desktop_tree_dir, transport, owner, collaborate=True, memories=notes) as (
            client,
            reader,
            writer,
        ):
            root = await client.get(reader)
            assert "New finding" not in root.text
            receipt = await commit(
                client, writer, nonce(await client.get(writer)), "note/add/New%20finding", "NOTE_CREATED"
            )
            latest = await client.get(named(root, "REFRESH"))
            assert "New finding" in latest.text and "Outside the share" not in latest.text
            listing = await client.get(link(latest, "AGENT MEMORY"))
            assert "Outside the share" not in listing.text
            item = await client.get(link(listing, "Read note." + receipt["id"]))
            assert "New finding" in item.text and "TARGET " not in item.text

    asyncio.run(scenario())


def test_collaboration_requires_explicit_regular_writer(desktop_tree_dir, monkeypatch):
    async def scenario():
        owner = Desktop(desktop_tree_dir / "owner")
        monkeypatch.setattr(owner, "_filesystem", Mock(side_effect=AssertionError("No system access")))
        await owner.command("set_relay", {"relay": "local"})
        for invalid in [
            {"collaborate": True},
            {"write": True, "collaborate": 1},
            {"write": True, "collaborate": "yes"},
            {"write": True, "terminal": True, "collaborate": True},
            {"write": True, "computer": True, "collaborate": True},
        ]:
            with pytest.raises(ValueError):
                await owner.command("start", dict(ttl=300, **invalid))
            assert owner.share is None

    asyncio.run(scenario())


async def edit_race(first, second, base, view, kind, command):
    a, b = await asyncio.gather(first.get(view), second.get(view))
    stale = target(a, kind)
    assert stale == target(b, kind) and nonce(a) != nonce(b)
    urls = [
        f"{base}/n/{nonce(page)}/b/{command}/{stale}/{value}" for page, value in [(a, "Red"), (b, "Blue")]
    ]
    replies = await asyncio.gather(first.get(urls[0]), second.get(urls[1]))
    assert sorted(r.status_code for r in replies) == [200, 409]
    winner = next(i for i, r in enumerate(replies) if r.status_code == 200)
    assert replies[1 - winner].json()["code"] == "TARGET_UNAVAILABLE"
    assert (await second.get(urls[1 - winner])).status_code == 409
    assert (await first.get(urls[winner])).json()["code"] == "ALREADY_APPLIED"
    fresh = await second.get(named(b, "REFRESH"))
    assert target(fresh, kind) != stale and ("Red", "Blue")[winner] in fresh.text
    return fresh


@BOTH
@pytest.mark.parametrize("kind", ["note", "file"])
def test_parallel_updates_and_reader_refresh(desktop_tree_dir, transport, kind):
    async def scenario():
        owner = Desktop(desktop_tree_dir / "owner")
        source = desktop_tree_dir / "Original.md"
        source.write_text("Old content", encoding="utf-8")
        if kind == "file":
            (entry,) = await owner.command("select_files", {"paths": [str(source)]})
            selected = {"files": [entry["id"]]}
            group, detail, command = "FILES", "FILE Original.md", "files/replace"
        else:
            note = await owner.command("add_memory", {"text": "Old content"})
            selected = {"memories": [note]}
            group, detail, command = "AGENT MEMORY", "Read note.", "note/update"

        async with (
            share(desktop_tree_dir, transport, owner, collaborate=True, **selected) as (
                first,
                reader,
                writer,
            ),
            httpx.AsyncClient(trust_env=False) as second,
        ):
            assert reader.startswith("http://127.0.0.1:") and writer.startswith("http://127.0.0.1:")

            async def address(client, base):
                listing = await client.get(link(await client.get(base), group))
                return link(listing, detail)

            view, plain = await asyncio.gather(address(first, writer), address(second, reader))
            before = await second.get(plain)
            assert "Old content" in before.text and "TARGET " not in before.text
            fresh = await edit_race(first, second, writer, view, kind, command)
            await commit(
                second,
                writer,
                nonce(fresh),
                f"{command}/{target(fresh, kind)}/Resolved",
                "NOTE_UPDATED" if kind == "note" else "FILE_UPDATED",
            )
            after = await first.get(named(before, "REFRESH"))
            assert (
                "Resolved" in after.text and "Old content" not in after.text and "TARGET " not in after.text
            )
            if kind == "file":
                assert source.read_bytes() == b"Resolved" and not owner.data.memories()
                assert (await second.get(link(after, "DOWNLOAD"))).content == b"Resolved"
            else:
                assert owner.data.memories() == [{"id": note, "text": "Resolved"}]
            assert owner.share.public()["writes"] == 2

    asyncio.run(scenario())


@BOTH
@pytest.mark.parametrize("empty", [False, True])
def test_whole_personal_memory_grant_is_dynamic_and_private(desktop_tree_dir, transport, empty):
    async def scenario():
        owner = Desktop(desktop_tree_dir / "owner")
        await owner.command("acknowledge_safety", {"accepted": True, "version": "0.8.3"})
        await owner.command("create_project", {"name": "Private"})
        await owner.command("add_memory", {"text": "Hidden project value"})
        await owner.command("select_project", {"id": None})
        archived = await owner.command("add_memory", {"text": "Archived value"})
        await owner.command(
            "organize_memory",
            {
                "id": archived,
                "project_id": None,
                "kind": "note",
                "pinned": False,
                "archived": True,
                "revision": 1,
            },
        )
        names = (
            {}
            if empty
            else {
                str(await owner.command("add_memory", {"text": f"Active fact {n}"})): f"Active fact {n}"
                for n in range(12)
            }
        )
        path = desktop_tree_dir / "unshared.txt"
        path.write_text("Hidden file")
        await owner.command("select_files", {"paths": [str(path)]})
        async with share(desktop_tree_dir, transport, owner, personal_memory=True) as (c, reader, writer):
            state = owner.share.public()
            assert state["personalMemory"] and state["write"] and state["sharedNotes"] == len(names)
            assert "my personal Freebotter memory" in state["prompt"].splitlines()[0]
            assert state["prompt"].endswith(writer)
            assert not any(term in state["prompt"] for term in ("Active fact", "Archived value", "Hidden"))
            assert owner.share.memories == names and not owner.share.entries
            first = await c.get(writer)
            assert "Personal memory includes all active memories" in first.text
            assert "check for a matching record" in first.text
            assert "As editor" not in first.text and "As reviewer" not in first.text
            read_view = await c.get(reader)
            assert "Personal memory includes all active memories" in read_view.text
            assert "check for a matching record" not in read_view.text
            assert "Change only what I explicitly request." not in read_view.text
            assert "PERSONAL MEMORY" in first.text and "unshared" not in first.text
            assert "Hidden" not in first.text and "Archived value" not in first.text
            assert (await c.get(writer + "/mem_" + archived)).status_code == 404
            saved = await commit(c, writer, nonce(first), "note/add/Keep%20this", "NOTE_CREATED")
            assert owner.share.public()["sharedNotes"] == len(names) + 1
            assert owner.share.memories[saved["id"]] == "Keep this"
            fresh = await c.get(named(first, "REFRESH"))
            listing = await c.get(link(fresh, "AGENT MEMORY"))
            page = await c.get(link(listing, "Read note." + saved["id"]))
            assert "Keep this" in page.text
            await commit(
                c, writer, nonce(fresh), f"note/update/{target(page, 'note')}/Edited", "NOTE_UPDATED"
            )
            assert owner.share.memories[saved["id"]] == "Edited"
            listing = await c.get(link(await c.get(reader), "AGENT MEMORY"))
            assert "Edited" in (await c.get(link(listing, "Read note." + saved["id"]))).text
        assert owner.data.verify_memory(saved["id"], "Edited")
        assert not owner.share

    asyncio.run(scenario())


def test_personal_memory_is_not_an_option_on_other_grants(desktop_tree_dir):
    async def scenario():
        owner = Desktop(desktop_tree_dir / "owner")
        await owner.command("set_relay", {"relay": "local"})
        valid = {"personal_memory": True, "write": True, "ttl": 300}
        with pytest.raises(ValueError):
            await owner.command("start", valid)
        await owner.command("acknowledge_safety", {"accepted": True, "version": "0.8.3"})
        for other in (
            {"write": False},
            {"personal_memory": 1},
            {"memories": []},
            {"files": []},
            {"ttl": 0},
            {"screen": None},
            {"collaborate": True},
            {"project_id": None},
            {"computer": True},
            {"terminal": True},
            {"allow_note": True},
        ):
            with pytest.raises(ValueError):
                await owner.command("start", valid | other)
            assert not owner.share
        await owner.command("create_project", {"name": "Private"})
        with pytest.raises(ValueError):
            await owner.command("start", valid)
        assert not owner.share

    asyncio.run(scenario())
