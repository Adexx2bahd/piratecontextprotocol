"""Black-box checks of offered writing links and their effects in synthetic desktop sessions."""

import asyncio
import json
import re
from contextlib import asynccontextmanager
from html import unescape
from urllib.parse import quote

import httpx
import pytest
from starlette.requests import Request
from test_desktop import link
from test_desktop_followup import controls, follow, offered
from test_desktop_session import nonce, target

from pcp import desktop, desktop_fs
from pcp.identifiers import generate_nonce


@asynccontextmanager
async def local(owner, **selection):
    """The real owner HTTP handler, without binding a port or connecting to any relay."""
    owner.local_url = "http://127.0.0.1:8000"
    await owner.command("set_relay", {"relay": "local"})

    async def route(scope, receive, send):
        response = await owner.http(Request(scope, receive))
        await desktop.desktop_headers(response, owner.settings)(scope, receive, send)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=route), trust_env=False) as client:
        state = await owner.command("start", dict(write=True, ttl=300, **selection))
        reader, writer = state["url"], state["prompt"].splitlines()[-1]
        assert reader != writer
        try:
            yield client, reader, writer
        finally:
            await owner.command("stop", {})
        assert (await client.get(writer)).status_code == (await client.get(reader)).status_code == 404


def draft(page):
    return json.loads(unescape(re.search(r'<pre id="draft">(.*?)</pre>', page.text)[1]))


def snapshot(page):
    text = re.search(r"^TEXT (.*?)\nOPEN (.*?)\n", unescape(page.text), re.M)
    return text[1], text[2], set(controls(page))


def test_every_offered_choice_has_consistent_undo_resume_and_preview(tmp_path):
    async def scenario():
        owner = desktop.Desktop(tmp_path)
        async with local(owner) as (client, reader, writer):
            assert "COMPOSE" not in controls(await client.get(reader))
            words = await follow(client, await client.get(writer), "COMPOSE")
            spelling = await follow(client, words, "CUSTOM WORD")
            prefix = await follow(client, spelling, "LETTER M", "LETTER o", "LETTER u")
            number = await follow(client, words, "NUMBERS", "DIGIT 4", "DIGIT 3")
            decimal = await follow(client, number, "DECIMAL")
            joined = await follow(client, prefix, "JOIN -")
            for incomplete in (decimal, joined):
                assert {"PREVIEW", "PREVIEW EXACT", "END NUMBER", "END WORD"}.isdisjoint(controls(incomplete))
            visited = set()
            for page in (words, spelling, prefix, number, decimal, joined):
                before = snapshot(page)
                for label in sorted(before[2] - {"UNDO", "RESUME"}):
                    visited.add(label.split()[0])
                    child = await follow(client, page, label)
                    undone = await follow(client, child, "UNDO")
                    resumed = await follow(client, child, "RESUME")
                    assert snapshot(undone) == before, label
                    assert snapshot(resumed) == snapshot(child), label
                    if label.startswith("PREVIEW"):
                        text = before[0] + ("." if label == "PREVIEW" else "")
                        assert draft(child) == draft(resumed) == {"note": text}
                        assert "CONFIRM SAVE" not in controls(child)
            assert visited >= {
                "WORD",
                "CUSTOM",
                "NUMBERS",
                "LETTER",
                "JOIN",
                "APPEND",
                "COMPLETE",
                "DIGIT",
                "DECIMAL",
                "FOLLOW",
                "END",
                "UPPERCASE",
                "LOWERCASE",
                "PREVIEW",
                "PUNCT",
            }
            assert (await owner.command("state", {}))["memories"] == []

    asyncio.run(scenario())


def test_independent_composer_saves_and_receipts_after_wrong_number(tmp_path):
    async def scenario():
        owner = desktop.Desktop(tmp_path)
        async with local(owner) as (client, reader, writer):
            page = await follow(client, await client.get(writer), "COMPOSE", "NUMBERS", "DIGIT 4", "DIGIT 3")
            wrong = await follow(client, page, "DIGIT 0")
            corrected = await follow(client, wrong, "UNDO", "RESUME", "DIGIT 7", "FOLLOW euros.", "PREVIEW")
            alternative = await follow(client, wrong, "FOLLOW euros.", "PREVIEW", "SAVE NOTE")
            assert draft(corrected) == {"note": "437 euros."}
            review = await follow(client, corrected, "SAVE NOTE")
            assert (await owner.command("state", {}))["memories"] == []
            result = await follow(client, review, "CONFIRM SAVE")
            proof = offered(result, "RECEIPT")
            conflict = await client.get(offered(alternative, "CONFIRM SAVE"))
            assert conflict.status_code == 409 and "SAVED AND VERIFIED" not in conflict.text
            second = await follow(
                client,
                result,
                "NEW NOTE",
                "CUSTOM WORD",
                "LETTER P",
                "UPPERCASE",
                "LETTER C",
                "UPPERCASE",
                "LETTER P",
                "PUNCT :",
                "NUMBERS",
                "DIGIT 3",
                "DECIMAL",
                "DIGIT 5",
                "PUNCT ,",
                "CUSTOM WORD",
                "LETTER a",
                "JOIN -",
                "LETTER b",
                "PREVIEW EXACT",
            )
            assert draft(second) == {"note": "PCP: 3.5, a-b"}
            saved = await follow(client, second, "SAVE NOTE", "CONFIRM SAVE")
            receipts = [proof, offered(saved, "RECEIPT")]
            assert receipts[0] != receipts[1]
            assert offered(await follow(client, review, "CONFIRM SAVE"), "RECEIPT") == proof
            for index, (address, expected) in enumerate(zip(receipts, ["437 euros.", "PCP: 3.5, a-b"]), 1):
                receipt = (await client.get(address)).json()
                assert receipt["saved"] and receipt["code"] == "RECEIPT"
                assert receipt["note"] == expected and receipt["id"] == str(index)
                assert (await client.get(address.replace(writer, reader, 1))).status_code == 404
            state = await owner.command("state", {})
            assert state["session"]["writes"] == 2
            assert [row["text"] for row in state["memories"]] == ["PCP: 3.5, a-b", "437 euros."]

    asyncio.run(scenario())


@pytest.fixture
def tree(desktop_tree_dir, monkeypatch):
    folder = desktop_tree_dir / "Visible"
    folder.mkdir()
    for module in (desktop, desktop_fs):
        monkeypatch.setattr(module, "local_roots", lambda: {"Demo": folder})
    monkeypatch.setattr(desktop_fs, "_mounts", lambda: {})
    monkeypatch.setattr(desktop_fs, "_fixed", lambda _: True)
    return folder, desktop.Desktop(desktop_tree_dir / "Workspace")


async def checked_write(client, writer, key, command, expected):
    address = f"{writer}/n/{key}/b/{command}"
    response = await client.get(address)
    assert response.status_code == 200
    applied = response.json()
    assert applied["saved"] and applied["code"] == expected
    receipt = (await client.get(f"{writer}/receipt/{key}")).json()
    assert receipt["saved"] and receipt["code"] == "RECEIPT"
    for field in ("state", "target", "note", "id"):
        assert receipt[field] == applied[field]
    assert (await client.get(address)).json()["code"] == "ALREADY_APPLIED"
    return applied


def test_repeated_writes_clear_recovery_updates_and_delayed_replays(tree):
    async def scenario():
        folder, owner = tree
        async with local(owner, computer=True) as (client, reader, writer):
            view = await client.get(link(await client.get(writer), "DIR Demo"))
            created = await checked_write(
                client,
                writer,
                nonce(view),
                "files/mkdir/" + target(view, "folder") + "/Reports",
                "FOLDER_CREATED",
            )
            target_file = folder / "Reports" / "budget.txt"
            create = f"files/create/{created['target']}/budget.txt/First"
            state = await checked_write(client, writer, created["next_nonce"], create, "FILE_CREATED")
            assert target_file.read_bytes() == b"First"
            for op, value, expected in (
                ("append", "\n437 €", "First\n437 €"),
                ("replace", "New draft", "New draft"),
                ("clear", None, ""),
                ("append", "Recovered", "Recovered"),
            ):
                old = state["target"]
                program = f"files/{op}/{old}" + ("/" + quote(value, safe="") if value is not None else "")
                state = await checked_write(client, writer, state["next_nonce"], program, "FILE_UPDATED")
                assert state["target"] != old and target_file.read_bytes() == expected.encode()
                assert (
                    await client.get(f"{writer}/n/{generate_nonce()}/b/files/clear/{old}")
                ).status_code == 409
            delayed = await client.get(f"{writer}/n/{created['next_nonce']}/b/{create}")
            assert delayed.json()["code"] == "ALREADY_APPLIED"
            assert (await client.get(f"{writer}/n/{generate_nonce()}/b/{create}")).status_code == 409
            assert target_file.read_bytes() == b"Recovered"
            first = await checked_write(
                client, writer, state["next_nonce"], "note/add/Before", "NOTE_CREATED"
            )
            second = await checked_write(
                client,
                writer,
                first["next_nonce"],
                "note/update/" + first["target"] + "/After",
                "NOTE_UPDATED",
            )
            assert first["id"] == second["id"] and second["note"] == "After"
            await checked_write(client, writer, second["next_nonce"], "note/add/Another", "NOTE_CREATED")
            assert (await client.get(reader + "/receipt/" + first["next_nonce"])).status_code == 404
            summary = await owner.command("state", {})
            assert summary["session"]["writes"] == 9
            assert [row["text"] for row in summary["memories"]] == ["Another", "After"]

    asyncio.run(scenario())


@pytest.mark.parametrize("event", ["removed", "replaced", "edited", "turned into a folder"])
def test_stale_selected_file_is_never_recreated_or_overwritten(tree, event):
    async def scenario():
        folder, owner = tree
        path = folder / "source.txt"
        path.write_bytes(b"selected")
        sibling = folder / "private.txt"
        sibling.write_bytes(b"never shared")
        (selected,) = await owner.command("select_files", {"paths": [str(path)]})
        async with local(owner, files=[selected["id"]]) as (client, reader, writer):
            root = await client.get(writer)
            files = await client.get(link(root, "FILES"))
            assert "private.txt" not in files.text
            page = await client.get(link(files, "FILE source.txt"))
            key = target(page, "file")
            program = f"/n/{nonce(page)}/b/files/clear/{key}"
            assert (await client.get(reader + program)).status_code == 404
            assert path.read_bytes() == b"selected"
            if event == "edited":
                path.write_bytes(b"externally edited")
            else:
                path.rename(folder / "old.txt")
                if event == "replaced":
                    path.write_bytes(b"new file")
                elif event == "turned into a folder":
                    path.mkdir()
            for attempt in (program, program, f"/receipt/{nonce(page)}"):
                response = await client.get(writer + attempt)
                assert response.status_code == 409
                assert not response.json()["saved"] and response.json()["code"] == "TARGET_UNAVAILABLE"
            if event == "removed":
                assert not path.exists()
            elif event == "turned into a folder":
                assert path.is_dir() and not list(path.iterdir())
            else:
                assert path.read_bytes() == (b"new file" if event == "replaced" else b"externally edited")
            if event != "edited":
                assert (folder / "old.txt").read_bytes() == b"selected"
            assert sibling.read_bytes() == b"never shared"
            assert not list(folder.glob(".pcp-*"))
            assert (await owner.command("state", {"brief": True}))["session"]["writes"] == 0

    asyncio.run(scenario())
