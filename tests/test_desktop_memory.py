"""Memory associations must follow the actual, isolated selection and one reading path."""

import asyncio
import re
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from test_desktop import link, relay
from test_desktop_session import named, nonce, share, target

from pcp import desktop, desktop_relay
from pcp.desktop_data import HISTORY, DesktopData
from pcp.desktop_memory import MemoryBrowser
from pcp.desktop_relevance import MemoryIndex
from pcp.desktop_vectors import Vectors, similarity, vectors
from pcp.identifiers import generate_nonce

BOTH = pytest.mark.parametrize("transport", ["local", "relay"])
SELECTION = {
    "1": "Marzipan bakery. Apples and sugar-free cakes for workshop ALP-9. See note.3.",
    "2": "Lighthouse cycling trip and bicycle routes at ORB-7. See note.3.",
    "3": "Both events meet on Friday. The coordinator will send the final lists.",
    "4": "Ingredients for ALP-9: almonds, berries and apricots. Workshop participant list due Friday.",
    "5": "Bicycles for ORB-7: helmets and lights. Cycling participant list due Friday.",
    "6": "How to get from Berlin to the airport?",
    "7": "Der Bus zum Flughafen fährt in Berlin am Freitag.",
    "8": "Fishing on the lake is fun.",
}


def test_models_are_local_and_invalid_resources_are_rejected(tmp_path):
    source = Path(__file__).resolve().parents[1] / "desktop" / "models" / "blink.q4"
    assert source.is_file()
    table = vectors()
    assert table is not None, "Install the checkout in editable mode to load desktop/models/blink.q4."
    assert len(table.vocab) == 250000
    for a, b, c in [
        ("Reisekosten", "travel expenses", "my favorite food"),
        ("customer support", "Kundendienst", "sailing trip"),
        ("Fahrrad", "bicycle", "mushrooms"),
        ("Der Bus zum Flughafen", "Bus to the airport", "Software installation"),
    ]:
        root = table.encode(a)
        assert similarity(root, table.encode(b)) > similarity(root, table.encode(c)) + 0.15
    with pytest.raises(ValueError):
        path = tmp_path / "invalid.q4"
        path.write_bytes(b"not a table")
        Vectors(path)


def test_scoped_retrieval_never_uses_another_path_or_only_matches_boilerplate():
    index = MemoryIndex(SELECTION)
    assert index.recommend(path=("1",))[0].key == "3"
    assert index.recommend(path=("2",))[0].key == "3"
    a = index.recommend(path=("1", "3"))
    b = index.recommend(path=("2", "3"))
    assert a[0].key == "4" and b[0].key == "5"
    assert a[0].reason.endswith("via note.1") and b[0].reason.endswith("via note.2")
    assert a == index.recommend(path=("1", "3"))
    assert not {"1", "3"} & {r.key for r in a}
    assert index.recommend(path=("6",))[0].key == "7"
    assert not index.recommend(path=("8",))
    assert not MemoryIndex({"1": "one"}).recommend(path=("1",))
    repeated = MemoryIndex(
        {"1": "Ben · A-4873", "2": "A-4873 sold", "3": "A-4873 SOLD", "4": "A-4873 proposed"}
    )
    assert len(repeated.recommend(path=("1",))) == 2
    fallback = MemoryIndex(SELECTION, semantic=False)
    assert fallback.recommend(path=("2", "3"))[0].key == "5"
    assert fallback.exact("CAKES")[0].key == "1"


def test_long_text_keeps_exact_match_and_only_an_excerpt_in_results():
    notes = {"1": "Early. " * 1600 + "Überweisung am 31. Juli", "2": "Unrelated"}
    m = MemoryIndex(notes)
    literal = m.exact("U\u0308berweisung")
    assert [r.key for r in literal] == ["1"]
    assert "Überweisung" in literal[0].snippet and len(literal[0].snippet) < 230
    assert m.recommend(query="Überweisung")[0].key == "1"
    assert not m.exact("August")


def test_link_origin_is_private_persistent_and_scoped(tmp_path):
    path = tmp_path / "home"
    db = DesktopData(path)
    key = db.add_memory("First note")
    assert not db.memory_records()[0]["via_link"]
    db.mark_link_note(key)
    db.mark_link_note(key)
    db.update_memory(key, "Edited")
    assert DesktopData(path).memory_records()[0]["via_link"]
    assert db.memories() == [{"id": key, "text": "Edited"}]
    other = DesktopData(tmp_path / "other")
    assert other.add_memory("Local") == key
    assert not other.memory_records()[0]["via_link"]
    db.remove_memory(key)
    with db._store._connect() as conn:
        assert not conn.execute("SELECT * FROM desktop_link_notes").fetchall()


def test_memory_metadata_and_history_migrate_and_are_bounded(tmp_path):
    path = tmp_path / "state"
    db = DesktopData(path)
    first = db.add_memory("Original")
    (row,) = db.memory_records()
    assert row["kind"] == "note" and row["revision"] == 1 and not row["history"]
    db.organize_memory(first, kind="preference", pinned=True, archived=False, revision=1)
    db.update_memory(first, "Second", revision=1)
    with pytest.raises(ValueError):
        db.update_memory(first, "Conflict", revision=1)
    with pytest.raises(ValueError):
        db.organize_memory(first, kind="note", pinned=False, archived=True, revision=1)
    db = DesktopData(path)
    (row,) = db.memory_records()
    assert row["pinned"] and row["kind"] == "preference" and row["history"]
    assert db.memory_history(first)[0]["text"] == "Original"
    db.restore_memory(first, 1, 2)
    assert db.memories() == [dict(id=first, text="Original")]
    assert db.memory_history(first)[0]["text"] == "Second"
    with pytest.raises(ValueError):
        db.restore_memory(first, 2, 2)
    for i in range(HISTORY + 3):
        db.update_memory(first, str(i))
    assert len(db.memory_history(first)) == HISTORY
    db.organize_memory(
        first, kind="next", pinned=True, archived=True, revision=db.memory_records()[0]["revision"]
    )
    assert not db.memories()
    assert not db.memory_records(archived=True)[0]["pinned"]
    with pytest.raises(ValueError):
        db.update_memory(first, "Not allowed while archived")
    db.remove_memory(first)
    assert not db.memory_records(archived=True)
    with db._store._connect() as conn:
        for table in ("desktop_note_info", "desktop_note_history"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    for kind, pin in (("bad", False), ("note", 1), ([], None)):
        with pytest.raises(ValueError):
            db.add_memory("No", kind=kind, pinned=pin)
    assert not db.memories()


@pytest.mark.parametrize("writer", [True, False])
@BOTH
def test_same_note_two_independent_navigation_trails(tmp_path, transport, writer):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        for key, text in SELECTION.items():
            assert await owner.command("add_memory", {"text": text}) == key
        await owner.command("add_memory", {"text": "Unselected ALP-9 and ORB-7 private", "pinned": True})
        async with (
            relay() if transport == "relay" else nullcontext("local") as origin,
            owner.listen(),
            httpx.AsyncClient(trust_env=False, timeout=12) as client,
        ):
            await owner.command("set_relay", dict(relay=origin))
            state = await owner.command("start", dict(memories=list(SELECTION), write=writer, ttl=300))
            reader, base = state["url"], state["prompt"].splitlines()[-1]

            async def visit(address):
                assert address.startswith(base)
                resp = await client.get(address)
                assert resp.status_code == 200
                assert "Unselected" not in resp.text and "note.9" not in resp.text
                assert ("ACCESS WRITE ENABLED" in resp.text) == writer
                return resp

            root = await visit(base)
            a, b = await asyncio.gather(*(visit(named(root, "MEMORY " + n)) for n in ("1", "2")))
            a_url, b_url = named(a, "RELATED 1"), named(b, "RELATED 1")
            assert a_url != b_url
            left, right = await asyncio.gather(visit(a_url), visit(b_url))
            for page in [left, right]:
                assert "AGENT MEMORY · note.3" in page.text
                assert "PREVIOUS NOTE" in page.text and "FOCUS HERE" in page.text
            assert "RELATED 1 │ note.4" in left.text and "RELATED 1 │ note.5" in right.text
            # A prefetch in a different branch is irrelevant to the original trail.
            again = await visit(named(left, "REFRESH"))
            assert "RELATED 1 │ note.4" in again.text
            assert "AGENT MEMORY · note.1" in (await visit(named(left, "PREVIOUS NOTE"))).text
            assert "PATH note.3" in (await visit(named(left, "FOCUS HERE"))).text
            if writer:
                item = await visit(named(left, "RELATED 1"))
                grant = target(item, "note")
                save = f"/n/{nonce(item)}/b/note/update/{grant}/Unrelated%20mountain%20trip"
                assert (await client.get(reader + save)).status_code == 404
                assert (await client.get(base + save)).json()["id"] == "4"
                assert "MEMORY STATE m1" in (await visit(a_url)).text
                updated = await visit(named(item, "REFRESH"))
                assert "Unrelated mountain trip" in updated.text and "REVISION 2" in updated.text
                assert "almonds" not in updated.text
                assert owner.data.memory_history("4")[0]["text"] == SELECTION["4"]
            await owner.command("stop", {})
            assert (await client.get(a_url)).status_code == 404
            assert (await client.get(b_url)).status_code == 404

    asyncio.run(scenario())


@BOTH
def test_direct_and_link_search_use_only_active_selected_notes(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        a = await owner.command(
            "add_memory", {"text": "Überweisung für ALP-9 · 437", "pinned": True, "kind": "decision"}
        )
        b = await owner.command("add_memory", {"text": "ALP-9 has this schedule."})
        c = await owner.command("add_memory", {"text": "ALP-9 NOT_SHARED"})
        d = await owner.command("add_memory", {"text": "ALP-9 ARCHIVED"})
        await owner.command(
            "organize_memory",
            dict(id=d, kind="note", pinned=False, archived=True, revision=1, project_id=None),
        )
        with pytest.raises(ValueError):
            await owner.command("preview", dict(memories=[a, d]))
        async with (
            relay() if transport == "relay" else nullcontext("local") as origin,
            owner.listen(),
            httpx.AsyncClient(trust_env=False) as client,
        ):
            await owner.command("set_relay", dict(relay=origin))
            state = await owner.command("start", dict(memories=[b, a], ttl=300))
            base = state["url"]

            async def read(url):
                page = await client.get(url)
                assert page.status_code == 200
                assert not any(
                    v in page.text
                    for v in ("ARCHIVED", "NOT_SHARED", f"note.{c}", "TARGET note", "NONCE:", "COMPOSE")
                )
                return page

            root = await read(base)
            assert root.text.index("note.1") < root.text.index("note.2")
            pinned = await read(named(root, "PINNED"))
            assert "note.1" in pinned.text and "note.2" not in pinned.text
            menu = await read(named(root, "SEARCH MEMORY"))
            for digit in "437":
                menu = await read(named(menu, "DIGIT " + digit))
            results = await read(named(menu, "FIND NOTES"))
            assert "MATCH 1 │ note.1" in results.text
            assert "note.1" in (await read(named(results, "MATCH 1"))).text
            match = re.search(r"Find: B(/n/([A-Za-z0-9_-]{16})/b/memory/find/)\{text\}", root.text)
            direct = base + match[1] + quote("Überweisung", safe="")
            for response in [await read(direct), await read(named(results, "EXACT MATCHES"))]:
                assert "437" in response.text
            assert (await client.head(direct)).status_code == 204
            assert (await client.get(direct.replace(match[2], generate_nonce()))).status_code == 404
            assert (await client.get(direct.replace("memory/find", "files/find"))).status_code == 404
            await owner.command("stop", {})
            assert (await client.get(direct)).status_code == 404

    asyncio.run(scenario())


def test_workspace_ownership_of_local_search_and_history(tmp_path):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        await owner.command("add_memory", {"text": "Original"})
        await owner.command("update_memory", {"id": "1", "text": "Personal-only Canary"})
        proj = await owner.command("create_project", {"name": "Kite"})
        await owner.command("add_memory", {"text": "Project-only Canary"})
        for key, args in [
            ("memory_history", dict(id="1")),
            ("find_memories", dict(query="Canary")),
            ("restore_memory", dict(id="1", revision=1, version=1)),
        ]:
            with pytest.raises(ValueError):
                await owner.command(key, dict(project_id=None, **args))
        assert not await owner.command("memory_history", {"id": "1", "project_id": proj["id"]})
        found = await owner.command("find_memories", dict(query="Canary", project_id=proj["id"]))
        assert len(found) == 1 and "Project-only" in found[0]["snippet"]
        assert "Personal-only" not in str(found)

    asyncio.run(scenario())


def test_stale_paging_and_exact_results_are_distinct():
    records = {str(i): f"Numbered evidence {i}" for i in range(1, 38)}
    browser = MemoryBrowser(records)
    listing, _ = browser.read("mem_list_0")
    next_page = next(link["node"] for link in listing["links"] if link["label"] == "NEXT")
    records["20"] = "Edited"
    browser.update("20", {"revision": 2})
    stale, _ = browser.read(next_page)
    assert (
        "changed" in str(stale) and "RESTART LIST" in str(stale) and "Numbered evidence 21" not in str(stale)
    )


def test_fallback_to_link_only_when_old_relay_cannot_accept_memory_queries(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(desktop_relay, "MEMORY_PROTOCOL", "old-unsupported")
        owner = desktop.Desktop(tmp_path / "owner")
        note = await owner.command("add_memory", dict(text="Willow 9"))
        async with relay() as url, owner.listen(), httpx.AsyncClient(trust_env=False) as client:
            await owner.command("set_relay", dict(relay=url))
            state = await owner.command("start", dict(memories=[note], ttl=300))
            root = await client.get(state["url"])
            assert "/memory/find/" not in root.text
            listing = await client.get(link(root, "AGENT MEMORY"))
            detail = await client.get(link(listing, "Read note.1"))
            assert "Willow 9" in detail.text
            menu = await client.get(named(root, "SEARCH MEMORY"))
            assert "/memory/find/" not in menu.text

    asyncio.run(scenario())


def test_information_gain_does_not_repeat_the_same_split_or_a_global_keyword():
    selected = {
        "1": "Shared AL-26 Hotel A",
        "2": "Shared AL-26 Hotel B",
        "3": "Shared DR-61 Station A",
        "4": "Shared DR-61 Station B",
        "5": "Shared CV-34 Field A",
        "6": "Shared CV-34 Field B",
    }
    topics = MemoryIndex(selected).topics()
    assert set(topics) == {("AL-26", 2), ("DR-61", 2), ("CV-34", 2)}
    assert not MemoryIndex({"1": "all", "2": "all"}).topics()


@BOTH
def test_full_group_is_one_get_and_never_switches_target_or_state(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "local")
        for key, text in SELECTION.items():
            assert await owner.command("add_memory", {"text": text}) == key
        member = await owner.command(
            "add_memory", {"text": "ALP-9 " + "other evidence " * 80 + "FINAL_MARKER"}
        )
        await owner.command("add_memory", {"text": "ALP-9 HIDDEN_MARKER", "pinned": True})
        async with share(tmp_path, transport, owner, memories=[*SELECTION, member]) as (c, reader, writer):
            root = await c.get(writer)
            topics = await c.get(named(root, "MEMORY TOPICS"))
            assert "TOPIC 1" in topics.text and "HIDDEN_MARKER" not in topics.text
            start = await c.get(named(root, "MEMORY 1"))
            assert "EXCERPT" in start.text and "FINAL_MARKER" not in start.text
            url = named(start, "READ TOGETHER")
            before = owner.share.reads
            full = await c.get(url)
            assert owner.share.reads == before + 1
            assert "HIDDEN_MARKER" not in full.text and "FINAL_MARKER" in full.text
            assert "TARGET note" not in full.text and "EDIT NOTE</a>" not in full.text
            references = set(re.findall(r"BEGIN note\.(\d+)", full.text))
            assert len(references) >= 2 and member in references
            selected = await c.get(named(full, "FOCUS 1"))
            assert "TARGET note" in selected.text
            assert not references.intersection(re.findall(r"RELATED \d+ │ note\.(\d+)", selected.text))
            n = nonce(selected)
            change = f"/n/{n}/b/note/update/{target(selected, 'note')}/Updated"
            assert (await c.get(writer + change)).json()["saved"]
            stale = await c.get(url)
            assert "Selection changed" in stale.text and "FINAL_MARKER" not in stale.text
            assert "BEGIN note." not in stale.text
            assert "TARGET note" not in (await c.get(reader)).text

    asyncio.run(scenario())


def test_numbers_are_complete_and_evidence_uses_current_version():
    records = {
        "1": "Proposal 470 with record ID FJ-581.",
        "2": "The signed decision is 437 EUR, code FJ-77A.",
        "3": "An unrelated 43.50 EUR item.",
        "4": "Order for €43. Quote number FJ-34.",
        "5": "The amount is 143 EUR.",
        "6": "Expense account 43,00 EUR.",
    }
    idx = MemoryIndex(records)
    assert [m.key for m in idx.recommend(query="43")] == ["4"]
    assert [m.key for m in idx.exact("43")] == ["4"]
    assert [m.key for m in idx.exact("437")] == ["2"]
    assert not idx.exact("FJ-77")
    browser = MemoryBrowser(records)
    _, root = browser.entry()
    device = next(r["node"] for r in root if r["label"].startswith("MEMORY 2 "))
    note, _ = browser.read(device)
    link = next(r["node"] for r in note["links"] if r["label"] == "CHECK VALUES")
    values, selected = browser.read(link)
    assert selected is None
    import json

    evidence = [json.loads(line) for line in values["lines"] if line.startswith("{")]
    signed = next(row for row in evidence if row["source"] == "note.2")
    assert signed["values"] == ["437", "FJ-77A"]
    assert "43" not in signed["values"]
    browser.update("2", {"revision": 2})
    assert "changed" in repr(browser.read(link)[0])


def test_late_facts_in_a_repetitive_document_are_shown_in_context():
    intro = "The project meeting covered several older decisions. We need a new status update. " * 32
    record = intro + "For the current account C9-528 the signed price is 249 EUR, reference NS-794."
    note = MemoryIndex({"1": "For account C9-528, check the project approval reference.", "2": record})
    result = note.recommend(path=("1",))[0]
    assert "249 EUR" in result.snippet and "NS-794" in result.snippet
    assert result.snippet.removeprefix("… ").removesuffix(" …") in record
    assert len(result.snippet) <= 214
    assert note.recommend(query="account C9-528")[0].key in ("1", "2")


def test_parallel_projects_without_explicit_references():
    docs = {
        "1": "Project Birchway is reviewing the delivery schedule and contract.",
        "2": "Project Maltwood is reviewing the delivery schedule and contract.",
        "3": "Our courier confirmed shipment schedules for these clients this morning.",
        "4": "Birchway expects its first parcel by Friday.",
        "5": "Die Ware für Maltwood wird am Mittwoch angeliefert.",
        "6": "The bakery menu for this morning includes bread and tea.",
    }
    index = MemoryIndex(docs)
    assert index.recommend(path=("1", "3"))[0].key == "4"
    assert index.recommend(path=("2", "3"))[0].key == "5"
    assert all(r.key not in {"2", "3", "5"} for r in index.recommend(path=("2", "3"), covered=("5",)))


def test_reference_selection_changes_do_not_rank_out_of_scope_notes():
    index = MemoryIndex({"1": "Case FJ-547, see note.29 for the cost.", "2": "FJ-547 is approved."})
    assert all(r.key == "2" for r in index.recommend(path=("1",)))
    assert not index.recommend(path=("29",))
    other = MemoryIndex({"1": "Invoice for the deployment", "2": "Invoice for a different order"})
    assert "FJ-547" not in repr(other.docs)
    assert "FJ-547" not in repr(index.docs)


@pytest.mark.parametrize("initial", [0, 7])
@BOTH
def test_editor_can_follow_its_own_new_note_without_leaking_to_reader(tmp_path, transport, initial):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        selected = [
            await owner.command("add_memory", {"text": f"Schedule for Larkwood {i}"}) for i in range(initial)
        ]
        await owner.command("add_memory", {"text": "Unselected personal canary"})
        async with share(tmp_path, transport, owner, memories=selected) as (c, reader, writer):
            page = await c.get(writer)
            key = nonce(page)
            raw = "Larkwood private result 791"
            result = (await c.get(writer + f"/n/{key}/b/note/add/" + quote(raw, safe=""))).json()
            assert result["saved"]
            root = await c.get(named(page, "REFRESH"))
            assert "EDITOR VIEW" in root.text and raw in root.text and "canary" not in root.text
            own = named(root, "MEMORY 1")
            detail = await c.get(own)
            assert raw in detail.text and target(detail, "note") == result["target"]
            # Even with the actual handle, a reader has no view of this node.
            assert (await c.get(own.replace(writer, reader, 1))).status_code == 404
            plain = await c.get(reader)
            assert "EDITOR VIEW" not in plain.text and raw not in plain.text
            search = re.search(r"Find: B(/n/[\w-]{16}/b/memory/find/)\{text\}", root.text)[1] + "791"
            assert raw in (await c.get(writer + search)).text
            assert (await c.get(reader + search)).status_code == 404
            assert not owner.share.collaborate
            updated = (
                await c.get(
                    writer + f"/n/{nonce(detail)}/b/note/append/{target(detail, 'note')}/%20confirmed"
                )
            ).json()
            assert updated["saved"] and updated["note"] == raw + " confirmed"
            assert updated["note"] in (await c.get(own)).text and raw not in (await c.get(reader)).text
            assert not owner.share.collaborate
            if selected:
                assert raw not in (await c.get(link(plain, "AGENT MEMORY"))).text
                assert "RELATED" in detail.text
            else:
                assert "AGENT MEMORY" not in plain.text

    asyncio.run(scenario())


def test_search_prefix_completions_are_local_literal_and_sensitive_to_path():
    idx = MemoryIndex(
        {
            "1": "Planning notes on Fair-Isle and the delivery journey.",
            "2": "Planning notes on Fjord-Seven and the bakery.",
            "3": "Our Fjord-Seven project needs flour.",
            "4": "The Fair-Isle delivery is delayed.",
            "5": "Important code ZR-39421.",
        }
    )
    assert idx.complete("f", path=("1",))[0][0] == "Fair-Isle"
    assert idx.complete("f", path=("2",))[0][0] == "Fjord-Seven"
    assert idx.complete("delivery f")[0][0] == "delivery Fair-Isle"
    assert idx.complete("zr-") == [("ZR-39421", 1)]
    assert not idx.complete("zr-39421")
    assert not idx.complete("Fjo", max_bytes=8)
    assert not idx.complete("No matching term ")
    assert not idx.complete("@other")
    assert all(v.startswith("prefix ") for v, _ in idx.complete("prefix F"))


@BOTH
def test_chat_can_finish_a_rare_term_in_one_click_and_reuse_its_original_branch(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "home")
        entries = [
            await owner.command("add_memory", dict(text=text))
            for text in [
                "Progress for Xylophonwerk · see note.2",
                "Progress for Xylophonwerk · approved 312",
                "Progress for Xanten · closed",
                "Progress for XH-277 NOT_SELECTED",
            ]
        ]
        async with share(tmp_path, transport, owner, memories=entries[:3]) as (c, reader, writer):

            async def visit(page, action):
                response = await c.get(named(page, action))
                assert response.status_code == 200 and "XH-277" not in response.text
                return response

            start = await c.get(reader)
            a = await visit(await visit(start, "MEMORY 1"), "SEARCH MEMORY")
            b = await visit(await visit(start, "MEMORY 3"), "SEARCH MEMORY")
            xa, xb = await asyncio.gather(visit(a, "LETTER x"), visit(b, "LETTER x"))
            assert "LOOK UP 1 │ Xylophonwerk" in xa.text
            assert "LOOK UP 1 │ Xanten" in xb.text
            match = await visit(xa, "LOOK UP 1")
            assert "FOCUS [Xylophonwerk]" in match.text and "312" in match.text
            assert "QUERY [x]" in (await visit(xa, "REFRESH")).text
            assert "QUERY []" in (await visit(xa, "UNDO")).text
            assert not owner.share.public()["writes"]

    asyncio.run(scenario())


def test_complete_number_and_code_matching_with_offsets_after_unicode_normalization():
    prefix = "Die Straße " * 480
    note = "437,50 and 1437 do not count. " + prefix + "Selected €437 here. " + "x " * 300
    idx = MemoryIndex(
        {"1": note, "2": "-437", "3": "FJ-437", "4": "Order FJ-437-W", "5": "+437", "6": "Item 437.00"}
    )
    assert [r.key for r in idx.exact("437")] == ["1"]
    assert "Selected €437 here" in idx.exact("437")[0].snippet
    assert [r.key for r in idx.exact("FJ-437")] == ["3"]
    assert [r.key for r in idx.exact("-437")] == ["2"]
    assert [r.key for r in idx.exact("437.00")] == ["6"]


def test_value_quotes_are_exact_untrusted_excerpts_and_do_not_mix_sources():
    import json

    from pcp.desktop_memory import _values

    record = "Long document. " * 80 + "Offset −12.50 Euro, signed +45. Reference YF-062."
    values, cut = _values(record)
    assert list(values) == ["−12.50", "+45", "YF-062"] and not cut
    many, cut = _values(" ".join(str(i) for i in range(30)))
    assert len(many) == 16 and cut
    assert _values("Q-" + "0" * 100)[1]
    memory = MemoryBrowser({"1": record, "2": "Previous price was 622 Euro."})
    start = memory.entry()[1]
    doc = next(link["node"] for link in start if link["label"].startswith("MEMORY 1 "))
    item = memory.read(doc)[0]
    key = next(x["node"] for x in item["links"] if x["label"] == "CHECK VALUES")
    result, _ = memory.read(key)
    rows = [json.loads(row) for row in result["lines"] if row.startswith("{")]
    row = next(r for r in rows if r["source"] == "note.1")
    assert row["coverage"] == "EXCERPT" and all(quote in record for quote in row["quotes"])
    assert "−12.50" in "".join(row["quotes"]) and "622" not in str(row)


def test_long_records_gain_from_their_middle_and_keep_the_previous_subject():
    a = "The rear wheel of the city bike has a puncture."
    b = "Der Fahrradladen flickt den defekten Schlauch am Hinterrad."
    c = "Spare inner tubes and a tire lever are in the bike bag."
    first = "Procurement board rules. The minutes will be shared with everyone on Monday.\n" * 19
    last = "\nReview. Check these items with the archive before moving the meeting." * 12
    all_notes = {
        "1": a,
        "2": first + b + last,
        "3": first + c + last,
        "4": first + "The minutes refer to the evening concert in the old city." + last,
        "5": first + "A city travel pass gives free entry to the art museum." + last,
        "6": first + "Finance approved payment of the subscription charges." + last,
        "7": "City engineers plan to widen the ring road.",
    }
    idx = MemoryIndex(all_notes)
    results = idx.recommend(path=("1",), limit=25)
    assert {row.key for row in results[:3]} >= {"2", "3"}
    assert b in next(row.snippet for row in results if row.key == "2")
    assert c in next(row.snippet for row in results if row.key == "3")
    assert idx.recommend(path=("1", "2"))[0].key == "3"
    assert idx.recommend(path=("1", "3"))[0].key == "2"
    assert idx.recommend(query="ring road")[0].key == "7"
    page = idx.recommend(path=("1",), limit=25, visible=range(1, 2))
    assert page[1] == results[1] and not page[0].snippet


def test_long_shared_note_can_cover_two_distinct_projects_without_reference_ids():
    bakery = "Our local bakery is preparing wheat-free cakes for weddings."
    rides = "Mountain bikers need a reliable helmet for the new downhill cycling route."
    unrelated = "The other workshop takes place at the industrial estate next to the library. "
    joined = "\n".join([unrelated * 6, bakery, rides, unrelated * 4])
    idx = MemoryIndex(
        {
            "1": "We are baking a wedding cake without flour from wheat.",
            "2": "I enjoy downhill mountain biking and need a new cycling helmet.",
            "3": joined,
            "4": "Gluten-free bread and cakes are sold at the local bakery.",
            "5": "The bicycle shop has safety equipment for cyclists in stock.",
            "6": "Books from the library go back on Friday.",
        }
    )
    left = idx.recommend(path=("1", "3"))
    right = idx.recommend(path=("2", "3"))
    assert left[0].key == "4" and right[0].key == "5"
    assert left == idx.recommend(path=("1", "3"))


def test_bundle_follows_new_sources_and_does_not_infer_a_last_click():
    docs = {
        "1": "Read note.2 and note.3 about the delivery.",
        "2": "Tracking the delivery. Further details can be found in note.4.",
        "3": "Delivery dates were confirmed by the distribution team.",
        "4": "Bananas, pears and apples.",
        "5": "Afternoon tea at the coffee shop.",
    }
    idx = MemoryIndex(docs)
    first = idx.recommend(path=("1",), group=("2", "3"))
    second = idx.recommend(path=("1",), group=("3", "2"))
    assert first == second and first[0].key == "4" and "via note.2" in first[0].reason
    assert not {r.key for r in first} & {"1", "2", "3"}
    browser = MemoryBrowser(docs)
    root = next(r["node"] for r in browser.entry()[1] if r["label"].startswith("MEMORY 1 "))
    record = browser.read(root)[0]
    group = next(r["node"] for r in record["links"] if r["label"] == "READ TOGETHER")
    full, key = browser.read(group)
    assert key is None
    opened = {line.split()[1] for line in full["lines"] if line.startswith("BEGIN note.")}
    steps = [r for r in full["links"] if r["label"].startswith("RELATED ")]
    assert "note.2" in opened and "note.3" in opened
    assert "note.4" not in opened and steps[0]["label"].endswith("note.4")
    further, key = browser.read(steps[0]["node"])
    assert key == "4" and not any(
        r["label"].startswith("RELATED ") and r["label"].split()[-1] in opened for r in further["links"]
    )


def test_paging_does_not_change_results_or_repeat_another_page():
    all_notes = {str(i): f"Agenda for release XR-67, month {i} and milestone {i + 1}." for i in range(1, 38)}
    browser = MemoryBrowser(all_notes)
    root = next(r["node"] for r in browser.entry()[1] if r["label"].startswith("MEMORY 1 "))
    pages = []
    page = browser.read(root)[0]
    for _ in range(5):
        ids = [r["label"].split()[-1] for r in page["links"] if r["label"].startswith("RELATED ")]
        assert ids and all(label not in sum(pages, []) for label in ids)
        assert any("FULL" in line for line in page["lines"])
        pages.append(ids)
        more = next((r["node"] for r in page["links"] if r["label"] == "MORE RELATED"), None)
        if not more:
            break
        page = browser.read(more)[0]
    assert len(pages) == 5
    prev = next(r["node"] for r in page["links"] if r["label"] == "PREV")
    again = browser.read(prev)[0]
    assert [r["label"].split()[-1] for r in again["links"] if r["label"].startswith("RELATED ")] == pages[-2]


def test_local_find_related_starts_from_selected_note_and_never_opens_a_share(tmp_path):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "local")
        for text in SELECTION.values():
            await owner.command("add_memory", dict(text=text))
        for args in [dict(anchor="0"), dict(anchor=3), dict(anchor=None), dict(anchor="3", query="Search")]:
            with pytest.raises(ValueError):
                await owner.command("find_memories", dict(project_id=None, **args))
        results = await owner.command("find_memories", dict(project_id=None, anchor="1"))
        assert results[0]["id"] == "3" and all(row["id"] != "1" for row in results)
        assert not owner.share
        await owner.command(
            "organize_memory",
            dict(project_id=None, id="3", revision=1, pinned=False, archived=True, kind="note"),
        )
        with pytest.raises(ValueError):
            await owner.command("find_memories", dict(project_id=None, anchor="3"))
        results = await owner.command("find_memories", dict(project_id=None, anchor="1"))
        assert results[0]["id"] == "4" and all(row["id"] != "3" for row in results)
        assert not owner.share

    asyncio.run(scenario())


def test_entry_scope_direct_topics_complete_bundles_and_early_value_check():
    data = {
        str(i): f"Scheduling for {name} case K-{i}."
        for i, name in enumerate(
            ("Birchwood", "Birchwood", "Witney", "Witney", "Tamarind", "Tamarind", "Tamarind"), 1
        )
    }
    data["2"] += "Project handoff. " * 56 + "QZ-437"
    browser = MemoryBrowser(data)
    lines, items = browser.entry()
    buttons = {e["label"].split(" · ")[0]: e["node"] for e in items}
    assert "MEMORY COVERAGE PARTIAL · 5 of 7" in "\n".join(lines)
    assert "QZ-437" not in "\n".join(lines)
    assert "TOPIC 1" in buttons and browser._index is None
    assert "QZ-437" in str(browser.read(buttons["CHECK VALUES"])[0])
    assert "QZ-437" in str(browser.read(buttons["READ TOGETHER"])[0])
    assert "FOCUS [" in str(browser.read(buttons["TOPIC 1"])[0])
    data["2"] = "Confirmed estimate 81"
    browser.update("2", {"revision": 2})
    for action in ("READ TOGETHER", "CHECK VALUES"):
        page, _ = browser.read(buttons[action])
        assert "QZ-437" not in str(page) and "Selection changed" in str(page)
        restart = next(x["node"] for x in page["links"] if x["label"] == "RESTART LIST")
        assert "Confirmed estimate 81" in str(browser.read(restart)[0])
    short = MemoryBrowser({"1": "Approved at 123.", "2": "Overall plan confirmed."})
    assert "MEMORY COVERAGE COMPLETE" in str(short.entry())
    assert len([r for r in short.entry()[1] if r["label"] == "CHECK VALUES"]) == 1


def test_question_can_find_a_linked_record_in_the_first_search_without_an_implied_click():
    docs = {
        "1": "The Vienna hotel reservation is confirmed. See note.5.",
        "2": "A new restaurant opened near the hotel in Vienna.",
        "3": "The hotel restaurant is in Austria.",
        "4": "The Vienna tourist pass includes public transport.",
        "5": "Key in locker 7B.",
        "6": "Lakeside parks are open until noon.",
    }
    idx = MemoryIndex(docs)
    query = "Hotel in Wien reservieren"
    plain = idx.recommend(query=query, limit=25)
    result = idx.search(query)
    assert result[:3] == plain[:3]
    assert all(r.key != "5" for r in plain)
    assert any(r.key == "5" and "note.1" in r.reason for r in result[:5])
    assert len({r.key for r in result}) == len(result)
    for exact in ["7B", "The Vienna hotel reservation"]:
        assert idx.search(exact) == idx.recommend(query=exact, limit=25)
    assert idx.search(query, limit=2) == idx.recommend(query=query, limit=2)
    assert idx.recommend(path=("1",))[0].key == "5"


def test_reviewer_entry_keeps_the_chosen_order_until_a_real_change():
    selected = {str(i): f"Approved event {i}" for i in range(12, 0, -1)}
    browser = MemoryBrowser(selected)
    before, buttons = browser.entry()
    assert "note.12" in str(before) and "note.2 " not in str(before)
    assert (
        next(item["label"] for item in buttons if item["label"].startswith("MEMORY 1 "))
        == "MEMORY 1 · note.12"
    )
    selected["13"] = "Updated event"
    browser.update("13", {"revision": 1})
    fresh, buttons = browser.entry()
    assert "note.13" in str(fresh)
    assert (
        next(item["label"] for item in buttons if item["label"].startswith("MEMORY 1 "))
        == "MEMORY 1 · note.13"
    )
