"""Exercise ordinary GET links, exact edits, and response loss over both Desktop transports."""

import asyncio
import hashlib
import json
import re
from html import unescape
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import test_desktop_shell
from test_desktop import link
from test_desktop_followup import controls, inert, offered
from test_desktop_navigation import computer
from test_desktop_session import BOTH, named, nonce, share
from test_desktop_shell import running, view

from pcp import desktop, desktop_fs, desktop_relay
from pcp.desktop_review import MAX_NOTE
from pcp.identifiers import generate_nonce
from pcp.link import gateway

folder = test_desktop_shell.folder


@pytest.fixture
def wide_window(monkeypatch):
    # Web clients wait for Retry-After. Deterministic link walks model that
    # time without adding many seconds to each provider-independent test.
    clock = iter(range(0, 200000, 3))
    monkeypatch.setattr(gateway, "time", SimpleNamespace(monotonic=lambda: next(clock)))


def exact_chars(text):
    keys = ["EXACT INPUT"]
    upper = True
    for ch in text:
        if ch in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZäöüßÄÖÜẞ":
            if upper != ch.isupper():
                keys.append("UPPERCASE" if ch.isupper() else "LOWERCASE")
            keys.append("LETTER " + ch)
        elif ch.isdigit():
            keys.append("DIGIT " + ch)
        elif ch == " ":
            keys.append("SPACE")
        elif ch == "\n":
            keys.append("LINE BREAK")
        elif ch == "\t":
            keys += ["SYMBOLS", "TAB"]
        elif ch in ".,:!?-_/€":
            keys.append("SYMBOL " + ch)
        elif ord(ch) < 128:
            keys += ["SYMBOLS", "SYMBOL " + ch]
        else:
            keys += [
                "INTERNATIONAL",
                "UNICODE",
                *("HEX " + digit for digit in f"{ord(ch):X}"),
                "INSERT " + ch,
            ]
        upper = False
    return keys


async def navigate(c, page, *keys):
    for key in keys:
        choices = controls(page)
        assert key in choices, (key, list(choices))
        url = choices[key]
        assert url.startswith("http://127.0.0.1:") and len(url) < 2001
        next_page = await c.get(url)
        assert next_page.status_code == 200, (key, next_page.status_code)
        page = next_page
    return page


@BOTH
def test_exact_keyboard_can_save_german_symbols_multiline_and_unicode(tmp_path, transport, wide_window):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "local")
        async with share(tmp_path, transport, owner) as (c, reader, writer):
            page = await c.get(writer)
            text = "Grüße, ÖPNV 4,75 €!\nID: Q-9\t/50% 📘"
            typed = await navigate(c, page, "COMPOSE", *exact_chars(text))
            assert "PREVIEW" not in controls(typed)
            resumed = await navigate(c, typed, "BACKSPACE", "UNDO", "RESUME")
            preview = await navigate(c, resumed, "PREVIEW EXACT")
            assert json.loads(unescape(re.search(r'<pre id="draft">(.*?)</pre>', preview.text)[1])) == {
                "note": text
            }
            review = await navigate(c, preview, "SAVE NOTE")
            assert "AS DECISION" in controls(review)
            typed_review = await navigate(c, review, "AS DECISION")
            confirm = offered(typed_review, "CONFIRM SAVE")
            assert "Gr" not in unescape(re.sub(r"[a-zA-Z0-9_-]{16,}", "-", confirm))
            assert (await c.get(confirm.replace(writer, reader, 1))).status_code == 404
            await inert(c, confirm)
            assert not owner.data.memories()
            result = await navigate(c, typed_review, "CONFIRM SAVE")
            assert "SAVED AND VERIFIED" in result.text
            proof = (await navigate(c, result, "RECEIPT")).json()
            assert proof["saved"] and proof["note"] == text
            assert proof["evidence"] == {
                "operation": "note/remember",
                "bytes": len(text.encode()),
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
            }
            assert owner.data.memory_records()[0]["kind"] == "decision"
            assert (await owner.command("state", {}))["memory_info"]["1"]["via_link"] is True
            assert "via_link" not in result.text
            other = await c.get(offered(review, "CONFIRM SAVE"))
            assert other.status_code == 409 and len(owner.data.memories()) == 1
            assert (await c.get(reader + "/writes")).status_code == 404
            assert "RECENT WRITES" not in controls(await c.get(reader))
            history = await navigate(c, await c.get(writer), "RECENT WRITES")
            assert text not in history.text and "note.1" in history.text
            assert (await navigate(c, history, "RECEIPT 1")).json()["note"] == text

    asyncio.run(scenario())


@BOTH
def test_edit_selected_note_and_append_use_the_displayed_revision(tmp_path, transport, wide_window):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        key = await owner.command("add_memory", dict(text="Initial"))
        async with share(tmp_path, transport, owner, memories=[key]) as (c, reader, writer):
            root = await c.get(writer)
            note = await navigate(c, root, "MEMORY 1")
            stale = await navigate(
                c, note, "EDIT NOTE", "CUSTOM WORD", "LETTER A", "PREVIEW EXACT", "REVIEW CHANGE"
            )
            assert "REPLACE NOTE" in stale.text and "CONFIRM CHANGE" in controls(stale)
            other = await navigate(c, await c.get(writer), "MEMORY 1")
            append = await navigate(
                c, other, "APPEND NOTE", *exact_chars("\nB"), "PREVIEW EXACT", "REVIEW CHANGE"
            )
            assert owner.data.memories()[0]["text"] == "Initial"
            applied = await navigate(c, append, "CONFIRM CHANGE")
            assert "SAVED AND VERIFIED" in applied.text
            assert (await navigate(c, applied, "RECEIPT")).json()["note"] == "Initial\nB"
            assert (await c.get(offered(stale, "CONFIRM CHANGE"))).status_code == 409
            refreshed = await navigate(c, note, "REFRESH")
            assert "Initial\nB" in refreshed.text
            status = await navigate(
                c,
                refreshed,
                "EDIT NOTE",
                "NUMBERS",
                "DIGIT 4",
                "DIGIT 3",
                "DIGIT 7",
                "PREVIEW EXACT",
                "REVIEW CHANGE",
                "CONFIRM CHANGE",
            )
            receipt = (await navigate(c, status, "RECEIPT")).json()
            assert receipt["note"] == "437" and receipt["id"] == key
            assert owner.data.memories() == [dict(id=key, text="437")]
            reader_note = await navigate(c, await c.get(reader), "MEMORY 1")
            assert not {"EDIT NOTE", "APPEND NOTE", "RECENT WRITES", "COMPOSE"}.intersection(
                controls(reader_note)
            )
            assert "437" in reader_note.text
            assert [r["text"] for r in owner.data.memory_history(key)] == ["Initial\nB", "Initial"]

    asyncio.run(scenario())


@BOTH
def test_link_edit_for_a_selected_original_never_targets_a_fixed_copy(
    desktop_tree_dir, transport, wide_window
):
    async def scenario():
        owner = desktop.Desktop(desktop_tree_dir / "owner")
        path = desktop_tree_dir / "current.md"
        path.write_text("Old", encoding="utf-8")
        (original,) = await owner.command("select_files", {"paths": [str(path)]})
        (copy,) = await owner.command("add_uploads", {"paths": [str(path)]})
        async with share(desktop_tree_dir, transport, owner, files=[original["id"], copy["id"]]) as (
            c,
            reader,
            writer,
        ):
            listing = await c.get(link(await c.get(writer), "FILES"))
            doc = await c.get(link(listing, "FILE current.md"))
            frozen = await c.get(link(listing, "FILE current (2).md"))
            assert "APPEND FILE" not in controls(frozen)
            review = await navigate(
                c, doc, "APPEND FILE", *exact_chars("\nOK."), "PREVIEW EXACT", "REVIEW CHANGE"
            )
            assert path.read_bytes() == b"Old"
            confirm = offered(review, "CONFIRM CHANGE")
            assert (await c.get(confirm, headers={"Sec-Fetch-Site": "cross-site"})).status_code == 403
            assert (await c.get(confirm + "?more=1")).status_code == 400
            assert (await c.get(confirm.replace(writer, reader, 1))).status_code == 404
            await inert(c, confirm)
            assert path.read_bytes() == b"Old"
            one, two = await asyncio.gather(c.get(confirm), c.get(confirm))
            assert all("SAVED AND VERIFIED" in p.text for p in (one, two))
            proof = (await navigate(c, one, "RECEIPT")).json()
            assert (
                path.read_bytes() == b"Old\nOK."
                and proof["evidence"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
            )
            current = await navigate(c, doc, "REFRESH")
            replace = await navigate(
                c, current, "REPLACE FILE", *exact_chars("R7"), "PREVIEW EXACT", "REVIEW CHANGE"
            )
            assert "replaces the entire" in replace.text
            result = await navigate(c, replace, "CONFIRM CHANGE")
            assert (await navigate(c, result, "RECEIPT")).json()["evidence"]["bytes"] == 2
            assert (
                path.read_bytes() == b"R7"
                and "Old" in (await c.get(link(listing, "FILE current (2).md"))).text
            )

    asyncio.run(scenario())


@BOTH
def test_link_only_creation_separates_name_and_text(desktop_tree_dir, monkeypatch, transport, wide_window):
    async def scenario():
        owner = desktop.Desktop(desktop_tree_dir / "Owner")
        root = desktop_tree_dir / "Chosen"
        root.mkdir()
        for module in (desktop, desktop_fs):
            monkeypatch.setattr(module, "local_roots", lambda: {"Demo": root})
        monkeypatch.setattr(desktop_fs, "_mounts", lambda: {})
        monkeypatch.setattr(desktop_fs, "_fixed", lambda _: True)
        async with share(root, transport, owner, computer=True) as (c, reader, writer):
            directory = await c.get(link(await c.get(writer), "DIR Demo"))
            assert "NEW TEXT FILE" not in controls(await c.get(link(await c.get(reader), "DIR Demo")))
            plan = await navigate(
                c, directory, "NEW FOLDER", *exact_chars("Out"), "PREVIEW EXACT", "REVIEW CHANGE"
            )
            assert not (root / "Out").exists()
            created = await navigate(c, plan, "CONFIRM CHANGE")
            assert (await navigate(c, created, "RECEIPT")).json()["evidence"] == {"operation": "files/mkdir"}
            child = await c.get(link(await navigate(c, directory, "REFRESH"), "DIR Out"))
            name = await navigate(
                c, child, "NEW TEXT FILE", *exact_chars("demo.txt"), "PREVIEW EXACT", "REVIEW CHANGE"
            )
            assert "CONFIRM CHANGE" not in controls(name) and "ENTER TEXT" in controls(name)
            content = await navigate(
                c, name, "ENTER TEXT", *exact_chars("Hi\nTwo"), "PREVIEW EXACT", "REVIEW CHANGE"
            )
            assert "NAME" not in controls(content) and "demo.txt" in content.text
            assert not (root / "Out" / "demo.txt").exists()
            result = await navigate(c, content, "CONFIRM CHANGE")
            assert (root / "Out" / "demo.txt").read_bytes() == b"Hi\nTwo"
            assert (await navigate(c, result, "RECEIPT")).json()["evidence"]["operation"] == "files/create"

    asyncio.run(scenario())


@BOTH
def test_approved_terminal_plan_works_with_links_only(folder, transport):
    async def scenario():
        async with running(folder, transport, write=True) as (owner, c, reader, writer):
            root = await view(c, writer)
            doc = await view(c, named(root, "COPY BY MONTH"))
            assert "REVIEW PLAN" in controls(doc) and "CONFIRM PLAN" not in controls(doc)
            readonly = await view(c, named(await view(c, reader), "COPY BY MONTH"))
            assert "REVIEW PLAN" not in controls(readonly) and "RECENT WRITES" not in controls(readonly)
            review = await navigate(c, doc, "REVIEW PLAN")
            assert "2024-04/view.jpg" in review.text
            confirm = offered(review, "CONFIRM PLAN")
            await inert(c, confirm)
            assert not (folder / "2024-04").exists()
            result = await navigate(c, review, "CONFIRM PLAN")
            proof = (await navigate(c, result, "RECEIPT")).json()
            assert proof["saved"] and proof["state"] == "v1" and "Copied 1 photo" in proof["result"]
            assert (folder / "2024-04/view.jpg").read_bytes() == (folder / "view.jpg").read_bytes()
            assert (await c.get(confirm)).status_code == 200
            assert owner.share.public()["writes"] == 1

    asyncio.run(scenario())


def append_template(response):
    return re.search(r"GET B(/draft/[a-zA-Z0-9_-]{16}/add/[a-zA-Z0-9_-]{22}/)\{text\}", response.text)[1]


@BOTH
def test_long_note_is_branch_local_and_verified_through_16kib(tmp_path, transport, wide_window):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        async with share(tmp_path, transport, owner) as (c, reader, writer):
            root = await c.get(writer)
            n = nonce(root)
            begin = re.search(r"GET B(/draft/[^/]+/start/)\{text\}", root.text)[1]
            assert n in begin
            prefix = "Quote 50% / A+B, €\n"
            address = writer + begin + quote(prefix, safe="")
            assert (await c.get(address.replace(writer, reader, 1))).status_code == 404
            await inert(c, address)
            first = await c.get(address)
            assert first.status_code == 200
            assert append_template(first) == append_template(await c.get(address))
            wrong = await c.get(writer + append_template(first) + "439")
            assert append_template(await navigate(c, wrong, "UNDO", "RESUME")) == append_template(first)
            expected = prefix + "437"
            current = await c.get(writer + append_template(first) + "437")
            while len(expected.encode()) < MAX_NOTE:
                left = MAX_NOTE - len(expected.encode())
                part = "ü" * min(280, left // 2) if left >= 2 else "X"
                url = writer + append_template(current) + quote(part, safe="")
                assert len(url) <= 2000
                current = await c.get(url)
                assert current.status_code == 200
                expected += part
            assert "SIZE 16384" in current.text
            assert (await c.get(writer + append_template(current) + "X")).status_code == 413
            assert (
                await c.get(writer + append_template(current).replace(n, generate_nonce()) + "X")
            ).status_code == 404
            review = await navigate(c, current, "REVIEW NOTE")
            other = await navigate(c, wrong, "REVIEW NOTE")
            assert not owner.data.memories()
            location = offered(review, "CONFIRM SAVE")
            assert len(location) < 500 and "Quote" not in location
            result = await navigate(c, review, "CONFIRM SAVE")
            assert (await navigate(c, result, "RECEIPT")).json()["note"] == expected
            assert owner.data.memories() == [dict(id="1", text=expected)]
            assert (await c.get(offered(other, "CONFIRM SAVE"))).status_code == 409
            assert (await c.get(location)).status_code == 200
            assert len(owner.data.memories()) == 1
            await owner.command("stop", {})
            assert (await c.get(location)).status_code == 404

    asyncio.run(scenario())


def test_delayed_write_ack_can_be_recovered_over_same_relay_session(monkeypatch):
    async def scenario():
        async with computer() as peer:
            n = generate_nonce()
            with monkeypatch.context() as patch:
                patch.setattr(desktop_relay, "WAIT", 0.10)
                task = asyncio.create_task(peer.client.get(peer.writer + f"/n/{n}/b/note/add/Synthetic"))
                cmd = await peer.message()
                assert cmd["t"] == "pcp" and cmd["nonce"] == n
                timed_out = await task
                assert timed_out.status_code == 503 and "UNVERIFIED" in timed_out.text
            journal = await peer.client.get(controls_from_origin(timed_out)["RECENT WRITES"])
            receipt = controls_from_origin(journal)["RECEIPT 1"]
            assert receipt == peer.writer + "/receipt/" + n
            data = {
                "code": "NOTE_CREATED",
                "status": 200,
                "id": "1",
                "note": "Synthetic",
                "target": None,
                "state": 1,
            }
            peer.send(id=cmd["id"], result=data)
            task = asyncio.create_task(peer.client.get(receipt))
            check = await peer.message()
            assert check["program"] is None and check["nonce"] == n
            peer.send(id=check["id"], result={**data, "code": "RECEIPT"})
            assert (await task).json()["note"] == "Synthetic"
            await peer.batch("ok-")

    asyncio.run(scenario())


def controls_from_origin(page):
    return {
        unescape(k): unescape(v) for v, k in re.findall(r'<a\b[^>]*\bhref="([^"]+)">([^<]+)</a>', page.text)
    }


@BOTH
@pytest.mark.parametrize("failure", ["lost_confirmation", "first_proof", "no_proof", "wrong_proof"])
def test_verify_the_same_local_receipt_after_commit(tmp_path, transport, failure, monkeypatch):
    from dataclasses import replace

    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        async with share(tmp_path, transport, owner, collaborate=True) as (c, reader, writer):
            page = await c.get(writer)
            key = nonce(page)
            request = writer + "/n/" + key + "/b/note/add/Verified"
            store = owner.data._store
            actual, lookup = store.execute_batch, store.read_receipt
            calls, reads = [], []

            def commit(**params):
                calls.append(params["nonce"])
                result = actual(**params)
                if failure == "lost_confirmation":
                    raise OSError("Lost local success reply")
                return result

            def proof(cap, token, **kwargs):
                reads.append(token)
                if failure == "no_proof" or (failure == "first_proof" and len(reads) == 1):
                    raise OSError("Cannot read local receipt")
                grant, version, receipt = lookup(cap, token, **kwargs)
                if failure == "wrong_proof":
                    receipt = replace(receipt, program_sha256="0" * 64)
                return grant, version, receipt

            with monkeypatch.context() as patch:
                patch.setattr(store, "execute_batch", commit)
                patch.setattr(store, "read_receipt", proof)
                first = await c.get(request)
                replay = await c.get(request)
                receipt = await c.get(writer + "/receipt/" + key)
                assert len(calls) == 1 and set(reads) == set(calls)
                assert len(owner.data.memories()) == 1
                if failure in ("lost_confirmation", "first_proof"):
                    assert first.json()["saved"] and receipt.json()["note"] == "Verified"
                    assert replay.json()["code"] == "ALREADY_APPLIED"
                    assert "Verified" in (await c.get(reader)).text
                    assert not owner.share.unverified
                else:
                    for result in (first, replay, receipt):
                        assert result.status_code == 503 and not result.json()["saved"]
                    assert "Verified" not in (await c.get(reader)).text
                    assert owner.share.unverified
            if failure in ("no_proof", "wrong_proof"):
                another = await c.get(writer + f"/n/{generate_nonce()}/b/note/add/Separate")
                assert another.json()["saved"] and owner.share.unverified
                assert len(owner.data.memories()) == 2

    asyncio.run(scenario())


@BOTH
def test_german_menu_and_exact_literal_input_are_distinct(tmp_path, transport, wide_window):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "desktop")
        async with share(tmp_path, transport, owner) as (c, _, base):
            page = await navigate(
                c, await c.get(base), "COMPOSE", "DEUTSCH", "WORD Ich", "WORD möchte", "CUSTOM WORD"
            )
            for ch in "äpfel":
                page = await navigate(c, page, "LETTER " + ch)
            exact = await navigate(
                c,
                page,
                "EXACT INPUT",
                "SYMBOL !",
                "LINE BREAK",
                "UPPERCASE",
                "LETTER Ü",
                "DIGIT 9",
                "PREVIEW EXACT",
            )
            assert json.loads(unescape(re.search(r'<pre id="draft">(.*?)</pre>', exact.text)[1])) == {
                "note": "Ich möchte äpfel!\nÜ9"
            }
            resumed = await navigate(c, exact, "UNDO", "RESUME")
            assert "SUGGESTIONS DE" in resumed.text
            assert not owner.data.memories()

    asyncio.run(scenario())


@BOTH
def test_invalid_and_oversized_memory_fragments_never_become_writes(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "desktop")
        async with share(tmp_path, transport, owner) as (c, reader, base):
            start = base + f"/draft/{generate_nonce()}/start/"
            for tail in ("%00", "%0D", "%FF", "bad%hh", "a/b", "x?other=1"):
                response = await c.get(start + tail)
                assert response.status_code in (400, 404, 422)
            assert (await c.get(start + "0" * 2100)).status_code == 414
            assert (await c.get(start + "ok", headers={"Origin": "https://other.invalid"})).status_code == 403
            assert (await c.get(start + "ok", headers={"Cookie": "session=invalid"})).status_code == 403
            assert not owner.data.memories()

    asyncio.run(scenario())


@BOTH
def test_exact_input_makes_empty_leading_trailing_and_double_spaces_visible(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "local")
        async with share(tmp_path, transport, owner) as (c, _, writer):
            page = await navigate(c, await c.get(writer), "COMPOSE", "EXACT INPUT")
            assert 'TEXT ""' in unescape(page.text) and "LENGTH 0" in page.text
            page = await navigate(c, page, "SPACE", "LETTER a", "SPACE", "SPACE")
            assert 'TEXT " a  "' in unescape(page.text) and "LENGTH 4" in page.text
            review = await navigate(c, page, "PREVIEW EXACT", "SAVE NOTE")
            assert " a  " in review.text
            result = await navigate(c, review, "CONFIRM SAVE")
            assert (await navigate(c, result, "RECEIPT")).json()["note"] == " a  "

    asyncio.run(scenario())


def test_public_writer_waits_for_the_original_receipt_after_a_real_delayed_commit(tmp_path, monkeypatch):
    import httpx
    from desktop_rotation import verified_write

    async def scenario():
        owner = desktop.Desktop(tmp_path / "local")
        async with share(tmp_path, "relay", owner) as (client, reader, writer):
            root = await client.get(writer)
            key = nonce(root)
            value = "After the delay · 437 €"
            address = writer + f"/n/{key}/b/note/remember/decision/" + quote(value, safe="")
            release = asyncio.Event()
            actual = owner.share._execute
            before = desktop_relay.WAIT
            programs = []
            replies = []

            async def delay(n, program):
                result = await actual(n, program)
                programs.append(program)
                if program is not None and not release.is_set():
                    await asyncio.wait_for(release.wait(), 5)
                return result

            async def on_response(reply: httpx.Response):
                replies.append(reply.status_code)
                if reply.status_code == 503:
                    monkeypatch.setattr(desktop_relay, "WAIT", before)
                    release.set()

            monkeypatch.setattr(owner.share, "_execute", delay)
            monkeypatch.setattr(desktop_relay, "WAIT", 0.15)
            client.event_hooks["response"].append(on_response)
            proof = await verified_write(client, writer, address, key, value)
            assert proof["code"] == "RECEIPT" and proof["note"] == value
            assert replies == [503, 200]
            assert len(programs) == 2 and programs[0] is not None and programs[1] is None
            assert owner.data.memories() == [dict(id="1", text=value)]
            assert (await client.get(reader + "/receipt/" + key)).status_code == 404
            assert (await client.get(address)).json()["code"] == "ALREADY_APPLIED"
            assert owner.share.public()["writes"] == 1

    asyncio.run(scenario())


def test_unconfirmed_write_never_reissues_a_mutation_without_proof():
    import httpx
    from desktop_rotation import verified_write

    async def scenario():
        key = generate_nonce()
        writer = "http://127.0.0.1:1234/desk/v2/synthetic-only"
        attempt = writer + f"/n/{key}/b/note/add/Draft"
        seen = []

        def interrupted(request):
            seen.append(str(request.url))
            if len(seen) == 1:
                return httpx.Response(503)
            return httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(interrupted), trust_env=False) as c:
            with pytest.raises(AssertionError, match="unconfirmed receipt"):
                await verified_write(c, writer, attempt, key, "Draft")
        assert seen == [attempt, writer + "/receipt/" + key]

    asyncio.run(scenario())
