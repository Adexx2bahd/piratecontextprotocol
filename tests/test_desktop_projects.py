"""Project storage and sharing using only temporary state and loopback transports."""

import asyncio
import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from unittest.mock import AsyncMock, Mock

import pytest
from test_desktop import link
from test_desktop_notes import BOTH, running
from test_desktop_session import commit, nonce

from pcp import desktop
from pcp.desktop_data import DesktopData
from pcp.desktop_projects import Projects


@pytest.fixture
def home(desktop_tree_dir):
    return desktop_tree_dir / "Owner"


def copied_text(data, upload):
    (source,) = data.entries([upload["id"]])
    return data.view(source["node"])["lines"]


def test_existing_workspace_and_project_copies_survive_restarts(home):
    original = home.parent / "costs.txt"
    original.write_text("Personal copy", encoding="utf-8")
    personal = DesktopData(home)
    personal.add_memory("Original")
    (personal_upload,) = personal.import_uploads([str(original)])
    projects = Projects(home, personal)
    assert projects.active is personal and projects.current is None and projects.list() == []
    first = projects.create("  Fjord Ä  ")
    assert re.fullmatch(r"[a-f0-9]{32}", first["id"]) and first["name"] == "Fjord Ä"
    assert projects.current == first and projects.active.memories() == projects.active.uploads() == []
    location = projects.active._home
    assert location == home / "projects" / first["id"] and not (home / first["name"]).exists()
    if os.name == "posix":
        assert stat.S_IMODE(location.stat().st_mode) == 0o700
        assert stat.S_IMODE((location / "desktop.db").stat().st_mode) == 0o600
    projects.active.add_memory("Approved 437 €")
    original.write_text("First project", encoding="utf-8")
    (uploaded,) = projects.active.import_uploads([str(original)])
    second = projects.create("Roadmap")
    assert projects.current == second and not projects.active.memories()
    projects.active.add_memory("Other note")
    original.write_text("Second project", encoding="utf-8")
    (another,) = projects.active.import_uploads([str(original)])
    original.unlink()
    assert len({personal_upload["id"], uploaded["id"], another["id"]}) == 3
    with pytest.raises(ValueError):
        projects.active.entries([uploaded["id"]])
    renamed = projects.rename(first["id"], "Fjord's budget")
    assert renamed == dict(first, name="Fjord's budget") and projects.current == second
    assert projects.select(first["id"]) == renamed and projects.active._home == location
    assert projects.active.memories() == [{"id": "1", "text": "Approved 437 €"}]
    assert projects.select(None) is None and projects.active is personal
    assert personal.memories() == [{"id": "1", "text": "Original"}]
    assert personal.uploads() == [personal_upload]
    assert "1 │ Personal copy" in copied_text(personal, personal_upload)
    fresh = Projects(home, DesktopData(home))
    assert fresh.current is None and fresh.list() == [renamed, second]
    assert fresh.active.memories() == personal.memories()
    for project, upload, contents, note in [
        (renamed, uploaded, "First project", "Approved 437 €"),
        (second, another, "Second project", "Other note"),
    ]:
        assert fresh.select(project["id"]) == project
        assert fresh.active.uploads() == [upload]
        assert "1 │ " + contents in copied_text(fresh.active, upload)
        assert fresh.active.memories() == [{"id": "1", "text": note}]


def test_catalog_validation_and_rename_never_change_selection_on_error(home):
    projects = Projects(home, DesktopData(home))
    first = projects.create("Überblick")
    before = projects.active
    for invalid in [
        None,
        True,
        42,
        "",
        "   ",
        ".",
        "..",
        "../other",
        "C:\\outside",
        "//share",
        "a/b",
        "a\0b",
        "test\n",
        "\u202eabc",
        "<script>",
        "x" * 81,
        "U\u0308BERBLICK",
    ]:
        with pytest.raises(ValueError):
            projects.create(invalid)
    for invalid in ["", "../other", str(home), "a" * 32, 123, True, "abc\0", first["id"] + "/../"]:
        with pytest.raises(ValueError):
            projects.select(invalid)
        with pytest.raises(ValueError):
            projects.rename(invalid, "new")
    with pytest.raises(ValueError):
        projects.rename(first["id"], "../other")
    assert projects.current == first and projects.active is before and projects.list() == [first]
    assert list((home / "projects").iterdir()) == [before._home]
    second = projects.create("Beta")
    with pytest.raises(ValueError):
        projects.rename(second["id"], "überblick")
    renamed = projects.rename(second["id"], "Gamma")
    assert projects.current == renamed
    renamed["id"] = "tampered"
    assert projects.current["id"] == second["id"]


def test_scope_and_private_tree_isolation(home):
    persistent = DesktopData(home)
    projects = Projects(home, persistent)
    project = projects.create("Fjord")
    workspace = projects.active
    source = home.parent / "draft.txt"
    source.write_text("Project only")
    (upload,) = workspace.import_uploads([str(source)])
    (temporary,) = workspace.select_files([str(source)])
    writer = workspace.open_note_writer(60)
    assert writer.execute(writer.nonce, "note/add/437")["code"] == "NOTE_CREATED"
    writer.close()
    projects.create("Other")
    assert not projects.active._store.list_grants() and not projects.active.memories()
    for path in [
        home / "desktop.db",
        workspace._home / "desktop.db",
        workspace._home / "uploads" / upload["id"],
    ]:
        for pick in [projects.active.select_files, projects.active.import_uploads]:
            with pytest.raises(ValueError):
                pick([str(path)])
    with pytest.raises(ValueError):
        projects.active.entries([temporary["id"]])
    assert projects.active.uploads() == [] and not persistent.memories()
    projects.select(project["id"])
    with pytest.raises(ValueError):
        projects.active.entries([temporary["id"]])
    assert projects.active.uploads() == [upload] and projects.active.memories()[0]["text"] == "437"


def test_replaced_project_never_rebinds_existing_workspace(home):
    projects = Projects(home, DesktopData(home))
    first = projects.create("One")
    selected = projects.active
    selected.add_memory("One")
    second = projects.create("Two")
    other = projects.active
    other.add_memory("Two")
    projects.select(first["id"])
    selected._home.rename(home / "holding")
    other._home.rename(selected._home)
    for action in (lambda: projects.active, selected.memories, lambda: selected.add_memory("Wrong")):
        with pytest.raises(ValueError):
            action()
    fresh = Projects(home, DesktopData(home))
    for key in (first["id"], second["id"]):
        with pytest.raises(ValueError):
            fresh.select(key)
        assert fresh.current is None
    assert DesktopData(selected._home).memories() == [dict(id="1", text="Two")]


@pytest.mark.parametrize("kind", ["container", "project", "uploads", "desktop.db", "desktop.db-wal"])
def test_redirected_project_paths_are_refused(home, kind):
    projects = Projects(home, DesktopData(home))
    record = projects.create("Fjord")
    data = projects.active
    projects.select(None)
    target = home.parent / "external"
    target.mkdir()
    path = {"container": home / "projects", "project": data._home}.get(kind, data._home / kind)
    directory = kind in ("container", "project", "uploads")
    if path.exists():
        path.rename(home / "holding")
    try:
        path.symlink_to(target if directory else target / "external.db", target_is_directory=directory)
    except OSError:
        pytest.skip("This test user cannot create symbolic links")
    with pytest.raises(ValueError):
        projects.select(record["id"])
    with pytest.raises(ValueError):
        data.add_memory("Blocked")
    assert not list(target.iterdir()) and projects.current is None
    if kind == "container":
        with pytest.raises(ValueError):
            Projects(home, DesktopData(home))


def test_hardlinked_database_rejected_before_opening(home):
    projects = Projects(home, DesktopData(home))
    record = projects.create("Fjord")
    db = projects.active._home / "desktop.db"
    projects.select(None)
    os.link(db, home.parent / "other.db")
    with pytest.raises(ValueError):
        projects.select(record["id"])


def test_separate_instances_cannot_create_duplicate_projects(home):
    a = Projects(home, DesktopData(home))
    b = Projects(home, DesktopData(home))

    def create(projects):
        try:
            return projects.create("Shared")
        except ValueError:
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(create, [a, b]))
    assert results.count(None) == 1 and len(a.list()) == 1
    assert len(list((home / "projects").iterdir())) == 1


@BOTH
def test_active_project_share_write_and_fresh_reader_after_restart(desktop_tree_dir, transport):
    async def scenario():
        source = desktop_tree_dir / "budget.csv"
        async with running(desktop_tree_dir, transport) as (owner, client):
            send = owner.command
            personal = await send("add_memory", {"text": "Personal item"})
            source.write_bytes(b"personal copy")
            (original,) = await send("add_uploads", {"paths": [str(source)]})
            project = await send("create_project", {"name": "Fjord & Coast"})
            key = project["id"]
            visible = await send("add_memory", {"text": "Proposal 470"})
            assert visible == personal == "1"
            await send("add_memory", {"text": "Omitted item"})
            source.write_bytes(b"project copy")
            (upload,) = await send("project_drop", {"paths": [str(source)], "project_id": key})
            assert upload["id"] != original["id"]
            source.write_bytes(b"later local change")
            selected = dict(memories=[visible], files=[upload["id"]], project_id=key, ttl=300, write=True)
            preview = await send("preview", selected)
            assert preview["memories"] == {visible: "Proposal 470"}
            share = await send("start", selected)
            reader, writer = share["url"], share["prompt"].splitlines()[-1]
            assert reader != writer and all(url.startswith("http://127.0.0.1:") for url in (reader, writer))
            for action, payload in [
                ("select_project", {"id": None}),
                ("create_project", {"name": "Another"}),
                ("rename_project", {"id": key, "name": "Other"}),
                ("project_drop", {"project_id": key, "paths": [str(source)]}),
            ]:
                with pytest.raises(ValueError):
                    await send(action, payload)
            entry = await client.get(writer)
            assert "PROJECT · Fjord & Coast" in unescape(entry.text) and key not in entry.text
            assert (
                "Proposal 470" in entry.text
                and "Personal item" not in entry.text
                and "Omitted item" not in entry.text
            )
            files = await client.get(link(entry, "FILES"))
            copy = await client.get(link(files, "FILE budget.csv"))
            assert "Fixed upload" in copy.text and "TARGET file" not in copy.text
            assert (await client.get(link(copy, "DOWNLOAD"))).content == b"project copy"
            operation = nonce(entry)
            saved = await commit(
                client, writer, operation, "note/add/Approved%20437%20%E2%82%AC", "NOTE_CREATED"
            )
            assert saved["id"] == "3" and saved["note"] == "Approved 437 €"
            receipt = await client.get(writer + "/receipt/" + operation)
            assert receipt.json()["code"] == "RECEIPT" and receipt.json()["note"] == saved["note"]
            assert saved["note"] not in (await client.get(reader)).text
            brief = await send("state", {"brief": True})
            assert brief["project"] == project and brief["session"]["writes"] == 1
            assert not set(brief).intersection({"projects", "uploads", "memories", "files"})
            await send("stop", {})
            assert (await client.get(writer)).status_code == (await client.get(reader)).status_code == 404
            await send("select_project", {"id": None})
            state = await send("state", {})
            assert state["memories"] == [dict(id=personal, text="Personal item")] and state["uploads"] == [
                original
            ]
        source.unlink()
        # A new Desktop instance and reader see the note only after an explicit selection.
        async with running(desktop_tree_dir, transport) as (owner, client):
            state = await owner.command("state", {})
            assert state["project"] is None and state["projects"] == [project]
            assert await owner.command("select_project", {"id": key}) == project
            active = await owner.command("state", {})
            assert active["memories"][0] == {"id": "3", "text": "Approved 437 €"}
            assert active["uploads"] == [upload]
            session = await owner.command("start", {"project_id": key, "memories": ["3"], "ttl": 300})
            assert session["url"].startswith("http://127.0.0.1:")
            root = await client.get(session["url"])
            assert saved["note"] in root.text and "Proposal 470" not in root.text
            assert "COMPOSE" not in root.text and "TARGET " not in root.text
            listing = await client.get(link(root, "AGENT MEMORY"))
            assert saved["note"] in (await client.get(link(listing, "Read note.3"))).text

    asyncio.run(scenario())


@BOTH
def test_project_switch_invalidates_old_selections(desktop_tree_dir, transport, monkeypatch):
    async def scenario():
        source = desktop_tree_dir / "ordinary.md"
        source.write_text("copy", encoding="utf-8")
        paths = [str(source)]
        # Never inspect actual displays. Switching must release an outstanding local preview.
        mocked = Mock(
            label="Mock",
            live=True,
            picker=False,
            preview=AsyncMock(return_value="preview"),
            close=AsyncMock(),
        )
        monkeypatch.setattr(desktop, "screens", AsyncMock(return_value=[mocked]))
        async with running(desktop_tree_dir, transport) as (owner, _):
            send = owner.command
            first = await send("create_project", {"name": "First"})
            original = await send("add_memory", {"text": "One"})
            (upload,) = await send("add_uploads", {"paths": paths})
            (temporary,) = await send("select_files", {"paths": paths})
            (screen,) = await send("screens", {})
            await send("screen_preview", {"id": screen["id"]})
            old = dict(project_id=first["id"], memories=[original], ttl=300)
            assert (await send("preview", old))["memories"] == {"1": "One"}
            second = await send("create_project", {"name": "Second"})
            mocked.close.assert_awaited_once()
            assert await send("add_memory", {"text": "Two"}) == original
            renamed = await send("rename_project", {"id": second["id"], "name": "Beta"})
            state = await send("state", {})
            assert state["project"] == renamed and state["projects"] == [first, renamed]
            assert not state["files"] and not state["uploads"]
            current = {"project_id": renamed["id"], "ttl": 300}
            for invalid in [
                old,
                {"memories": [original]},
                dict(current, files=[temporary["id"]]),
                dict(current, files=[upload["id"]]),
                dict(current, screen=screen["id"]),
            ]:
                for action in ("preview", "start"):
                    with pytest.raises(ValueError):
                        await send(action, invalid)
            for stale in (first["id"], None):
                with pytest.raises(ValueError):
                    await send("project_drop", {"paths": paths, "project_id": stale})
            assert not (await send("state", {}))["uploads"]
            assert (await send("preview", dict(current, memories=["1"])))["memories"] == {"1": "Two"}
            await send("select_project", {"id": first["id"]})
            restored = await send("state", {})
            assert restored["files"] == [] and restored["uploads"] == [upload]
            assert restored["memories"] == [{"id": "1", "text": "One"}]
            await send("select_project", {"id": None})
            with pytest.raises(ValueError):
                await send("project_drop", {"paths": paths, "project_id": first["id"]})
            with pytest.raises(ValueError):
                await send("start", old)

    asyncio.run(scenario())
