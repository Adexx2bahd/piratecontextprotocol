"""One private note via an explicit Desktop writer. All traffic stays on loopback."""

import asyncio
import re
import time
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from urllib.parse import quote

import httpx
import pytest
from test_desktop import link, relay

from pcp.desktop import Desktop

NOTE = "Erfolgreich!"
BOTH = pytest.mark.parametrize("transport", ["local", "relay"])


@dataclass(frozen=True)
class Grant:
    reader: str
    writer: str
    nonce: str

    def add(self, text=NOTE, *, options="", route="b"):
        return f"{self.writer}/n/{self.nonce}/{route}/{options}note/add/{quote(text, safe='')}"

    @property
    def receipt(self):
        return f"{self.writer}/receipt/{self.nonce}"


@asynccontextmanager
async def running(tmp_path, transport):
    owner = Desktop(tmp_path / "owner")
    endpoint = relay() if transport == "relay" else nullcontext("local")
    async with endpoint as target, owner.listen(), httpx.AsyncClient(trust_env=False) as client:
        await owner.command("set_relay", {"relay": target})
        yield owner, client


async def start(owner, **options):
    session = await owner.command("start", {"allow_note": True, "ttl": 300, **options})
    reader = session["url"]
    writer = session["prompt"].splitlines()[-1]
    assert reader.startswith("http://127.0.0.1:") and writer.startswith("http://127.0.0.1:")
    assert writer != reader and "X-PCP-Write" not in session["prompt"]
    # Legacy one-note clients still need exactly one nonce in the handoff.
    (nonce,) = re.findall(r"^NONCE: ([a-zA-Z0-9_-]{16})$", session["prompt"], re.M)
    assert nonce == owner.share.writer.nonce and session["prompt"].count(nonce) == 1
    assert writer == reader.rsplit("/", 1)[0] + "/" + owner.share.writer.cap
    assert re.findall(r"https?://\S+", session["prompt"]) == [writer]
    assert "Add only the single note I explicitly request." in session["prompt"]
    assert nonce not in reader and nonce not in writer
    return Grant(reader, writer, nonce)


def proof(response, text, *, code=None):
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    answer = response.json()
    assert answer["saved"] is True and answer["note"] == text
    assert isinstance(answer["id"], str) and answer["id"].isdigit()
    if code:
        assert answer["code"] == code
    return {"id": answer["id"], "note": text}


async def assert_saved(owner, saved):
    session = (await owner.command("state", {"brief": True}))["session"]
    assert session["saved"] == saved
    state = await owner.command("state", {})
    assert state["memories"] == [{"id": saved["id"], "text": saved["note"]}]


@BOTH
@pytest.mark.parametrize("second", [NOTE, "Another decision"])
def test_simultaneous_gets_alias_replay_and_receipt(tmp_path, transport, second):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            texts = (NOTE, second)
            results = await asyncio.gather(
                client.get(grant.add()), client.get(grant.add(second, route="batch"))
            )
            committed = [
                i
                for i, r in enumerate(results)
                if r.status_code == 200 and r.json()["code"] == "NOTE_CREATED"
            ]
            assert len(committed) == 1, [r.status_code for r in results]
            winner = committed[0]
            saved = proof(results[winner], texts[winner])
            if second == NOTE:
                assert proof(results[1 - winner], NOTE, code="ALREADY_APPLIED") == saved
            else:
                assert results[1 - winner].status_code == 409
            retry = await client.get(grant.add(texts[winner]))
            assert proof(retry, texts[winner], code="ALREADY_APPLIED") == saved
            assert (await client.get(grant.add("Changed"))).status_code == 409
            assert proof(await client.get(grant.receipt), texts[winner]) == saved
            await assert_saved(owner, saved)
            assert await owner.command("stop", {})
            for url in (grant.writer, grant.add(), grant.receipt):
                assert (await client.get(url)).status_code == 404

    asyncio.run(scenario())


@BOTH
def test_writer_landing_dry_run_version_conflict_and_exact_bytes(tmp_path, transport):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            entry = await client.get(grant.writer)
            assert entry.status_code == 200 and f"NONCE: {grant.nonce}" in entry.text
            state = re.search(r"\bSTATE: v(\d+)\b", entry.text)[1]
            assert (await client.get(grant.receipt)).status_code == 404
            text = "Fjord /--/ 437 € · literal %2F\n第二行"
            dry = await client.get(grant.add(text, options="opt/dry_run/--/"))
            assert dry.status_code == 200 and dry.json()["saved"] is False
            assert dry.json()["code"] == "DRY_RUN"
            stale = await client.get(grant.add(text, options=f"opt/expect/v{int(state) + 1}/--/"))
            assert stale.status_code == 409 and stale.json()["code"] == "VERSION_CONFLICT"
            assert (await client.get(grant.receipt)).status_code == 404
            assert not (await owner.command("state", {}))["memories"]
            options = f"opt/expect/v{state}/--/"
            url = grant.add(text, options=options)
            created = await client.get(url)
            saved = proof(created, text, code="NOTE_CREATED")
            assert created.json()["state"] == f"v{int(state) + 1}"
            # Replay is resolved before evaluating the now-stale version guard.
            alias = grant.add(text, options=options, route="batch")
            assert proof(await client.get(alias), text, code="ALREADY_APPLIED") == saved
            assert (await client.get(url.replace("%2F", "%2f", 1))).status_code == 409
            receipt = await client.get(grant.receipt)
            assert proof(receipt, text, code="RECEIPT") == saved
            assert receipt.json()["state"] == created.json()["state"]
            await assert_saved(owner, saved)

    asyncio.run(scenario())


@BOTH
def test_share_checks_the_original_version_even_without_explicit_guard(tmp_path, transport):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            # Simulate another local writer advancing the workspace after the link was copied.
            other = owner.data.add_memory("Independent edit")
            conflict = await client.get(grant.add())
            assert conflict.status_code == 409 and conflict.json()["code"] == "VERSION_CONFLICT"
            assert not (await client.get(grant.receipt)).is_success
            state = await owner.command("state", {})
            assert state["memories"] == [{"id": other, "text": "Independent edit"}]
            assert state["session"]["saved"] is None

    asyncio.run(scenario())


@BOTH
def test_previews_and_invalid_authorities_never_consume_the_write(tmp_path, transport):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            url = grant.add()
            for old in (grant.reader + "/notes", grant.writer + "/notes", grant.writer, url):
                assert (await client.post(old, json={"note": NOTE})).status_code == 405
            head = await client.head(url)
            assert not head.content and (head.status_code == 204 or 400 <= head.status_code < 500)
            for extra in ({"Purpose": "preview"}, {"Sec-Purpose": "prefetch"}, {"User-Agent": "Slackbot"}):
                hint = await client.get(url, headers=extra)
                assert hint.status_code == 204 or 400 <= hint.status_code < 500
                assert NOTE not in hint.text
            for headers in (
                {"Origin": "https://other.example"},
                {"Cookie": "example=true"},
                {"Host": "other.example"},
            ):
                assert 400 <= (await client.get(url, headers=headers)).status_code < 500
            assert 400 <= (await client.get(url + "?preview=1")).status_code < 500
            body = await client.request("GET", url, content=b"ignored")
            assert 400 <= body.status_code < 500
            assert (await client.get(grant.receipt)).status_code == 404
            state = await owner.command("state", {})
            assert not state["memories"] and not state["session"].get("saved")
            await assert_saved(owner, proof(await client.get(url), NOTE, code="NOTE_CREATED"))

    asyncio.run(scenario())


@BOTH
def test_scope_and_strict_percent_encoding_at_url_limit(tmp_path, transport):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            prefix = grant.add("")
            for tail in ("", "%FF", "%20", "%00", "%ZZ", "a/b", "one/--/note/add/two"):
                assert 400 <= (await client.get(prefix + tail)).status_code < 500
            task = grant.add().replace("/note/add/", "/task/add/")
            assert 400 <= (await client.get(task)).status_code < 500
            wrong = ("B" if grant.nonce[0] == "A" else "A") + grant.nonce[1:]
            for url in (grant.add(), grant.receipt):
                assert 400 <= (await client.get(url.replace(grant.nonce, wrong))).status_code < 500
            available = 2000 - len(prefix.encode())
            text = "ü" * (available // 6) + "x" * (available % 6)
            url = grant.add(text)
            assert len(url.encode()) == 2000
            assert (await client.get(url + "x")).status_code == 414
            assert not (await owner.command("state", {}))["memories"]
            await assert_saved(owner, proof(await client.get(url), text))

    asyncio.run(scenario())


@BOTH
def test_long_text_requires_an_explicit_local_review(tmp_path, transport):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            # Use two-byte characters to check the UTF-8 limit, independent of the GET URL budget.
            text = "ü" * 8192
            with pytest.raises(ValueError):
                await owner.command("review_note", {"draft": text + "x"})
            review = await owner.command("review_note", {"draft": text})
            assert review["note"] == text
            assert not (await owner.command("state", {}))["memories"]
            saved = await owner.command("save_note", {"review_id": review["review_id"]})
            assert saved["note"] == text
            assert text not in (await client.get(grant.reader)).text
            assert (await client.get(grant.add())).status_code == 409
            await assert_saved(owner, saved)

    asyncio.run(scenario())


@BOTH
def test_return_is_private_and_authority_is_bound_to_one_share(tmp_path, transport):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            visible = await owner.command("add_memory", {"text": "Public project"})
            grant = await start(owner, memories=[visible])
            denied = grant.add().replace(grant.writer, grant.reader)
            assert 400 <= (await client.get(denied)).status_code < 500
            saved = proof(await client.get(grant.add()), NOTE, code="NOTE_CREATED")
            root = await client.get(grant.reader + "?utm_source=chatgpt.com")
            listing = await client.get(link(root, "AGENT MEMORY"))
            detail = await client.get(link(listing, "Read note." + visible))
            for response in (root, listing, detail):
                assert "Public project" in response.text
                assert NOTE not in response.text and grant.writer not in response.text
                assert grant.nonce not in response.text
            assert (await client.get(grant.reader + "/mem_" + saved["id"])).status_code == 404
            receipt = await client.get(grant.receipt.replace(grant.writer, grant.reader))
            assert 400 <= receipt.status_code < 500 and NOTE not in receipt.text
            await owner.command("stop", {})
            reader = await owner.command("start", {"memories": [saved["id"]]})
            assert "NONCE:" not in reader["prompt"] and reader["prompt"].splitlines()[-1] == reader["url"]
            assert NOTE in (await client.get(reader["url"])).text
            action = grant.add("Unapproved").replace(grant.writer, reader["url"])
            assert 400 <= (await client.get(action)).status_code < 500
            await owner.command("stop", {})
            fresh = await start(owner)
            assert fresh.writer != grant.writer and fresh.nonce != grant.nonce
            wrong = grant.add("Unapproved").replace(grant.writer, fresh.writer)
            assert 400 <= (await client.get(wrong)).status_code < 500
            assert len((await owner.command("state", {}))["memories"]) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("draft", [NOTE, '{"note":"Erfolgreich!"}', '```json\n{"note":"Erfolgreich!"}\n```'])
def test_local_review_requires_matching_confirmation_and_uses_the_same_allowance(tmp_path, draft):
    async def scenario():
        async with running(tmp_path, "local") as (owner, client):
            grant = await start(owner)
            replaced = await owner.command("review_note", {"draft": "Superseded"})
            review = await owner.command("review_note", {"draft": draft})
            assert review["note"] == NOTE and review["review_id"]
            with pytest.raises(ValueError):
                await owner.command("save_note", {"review_id": replaced["review_id"]})
            with pytest.raises(ValueError):
                await owner.command("save_note", {"review_id": review["review_id"], "note": "Unreviewed"})
            assert not (await owner.command("state", {}))["memories"]
            saved = await owner.command("save_note", {"review_id": review["review_id"]})
            assert saved["note"] == NOTE
            assert await owner.command("save_note", {"review_id": review["review_id"]}) == saved
            assert (await client.get(grant.add("Another"))).status_code == 409
            await assert_saved(owner, saved)

    asyncio.run(scenario())


def test_unconfirmed_or_stale_draft_is_never_saved(tmp_path):
    async def scenario():
        async with running(tmp_path, "local") as (owner, client):
            await start(owner)
            for raw in (" ", '{"note":true}', '{"note":"one","note":"two"}', '{"note":"ok","url":"other"}'):
                with pytest.raises(ValueError):
                    await owner.command("review_note", {"draft": raw})
            review = await owner.command("review_note", {"draft": NOTE})
            confirm = {"review_id": review["review_id"]}
            await owner.command("stop", {})
            with pytest.raises(ValueError):
                await owner.command("save_note", confirm)
            grant = await start(owner)
            with pytest.raises(ValueError):
                await owner.command("save_note", confirm)
            review = await owner.command("review_note", {"draft": "Owner draft"})
            saved = proof(await client.get(grant.add()), NOTE)
            with pytest.raises(ValueError):
                await owner.command("save_note", {"review_id": review["review_id"]})
            await assert_saved(owner, saved)

    asyncio.run(scenario())


@BOTH
def test_expiry_or_disconnect_invalidates_both_return_paths(tmp_path, transport):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            review = await owner.command("review_note", {"draft": NOTE})
            share = owner.share
            if transport == "local":
                share.deadline = time.monotonic() - 1
            else:
                await share.ws.close()
                await asyncio.wait_for(share.task, 5)
            with pytest.raises(ValueError):
                await owner.command("save_note", {"review_id": review["review_id"]})
            assert (await client.get(grant.add())).status_code == 404
            state = await owner.command("state", {})
            assert not state["memories"] and state["session"] is None

    asyncio.run(scenario())


@BOTH
def test_unknown_outcome_after_local_commit_never_repeats_write(tmp_path, transport, monkeypatch):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            commit = owner.data._store.execute_batch

            def lose_confirmation(**kwargs):
                result = commit(**kwargs)
                assert result.result == "OK"
                raise OSError("Synthetic failure after commit")

            with monkeypatch.context() as patch:
                patch.setattr(owner.data._store, "execute_batch", lose_confirmation)
                response = await client.get(grant.add())
                assert response.status_code == 503
                assert response.json()["saved"] is False
            state = await owner.command("state", {})
            assert state["session"]["saved"] is None
            assert state["session"]["unverified"]
            assert [row["text"] for row in state["memories"]] == [NOTE]
            saved = proof(await client.get(grant.receipt), NOTE, code="RECEIPT")
            assert proof(await client.get(grant.add()), NOTE, code="ALREADY_APPLIED") == saved
            await assert_saved(owner, saved)

    asyncio.run(scenario())


@BOTH
def test_saved_response_agrees_with_persisted_multiline_text(tmp_path, transport):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            text = "Fjord\r\nApproved · 437 €"
            response = await client.get(grant.add(text))
            saved = proof(response, text.replace("\r\n", "\n"))
            await assert_saved(owner, saved)

    asyncio.run(scenario())


@BOTH
def test_writer_compose_inert_preview_only_exact_get_commits(tmp_path, transport):
    """No client-generated URL, body or custom header is needed to submit the offered WRITE."""
    from html import unescape

    def choice(page, label):
        assert page.status_code == 200
        actions = re.findall(r'<a href="([^"]+)">([^<]+)</a>', page.text)
        return next(unescape(url) for url, text in actions if unescape(text).split(" · ")[0] == label)

    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            grant = await start(owner)
            assert "COMPOSE" not in (await client.get(grant.reader)).text
            assert (await client.get(grant.reader + "/write")).status_code == 404
            page = await client.get(grant.writer)
            for label in (
                "COMPOSE",
                "CUSTOM WORD",
                "LETTER E",
                "LETTER r",
                "LETTER f",
                "LETTER o",
                "LETTER l",
                "LETTER g",
                "LETTER r",
                "LETTER e",
                "LETTER i",
                "LETTER c",
                "LETTER h",
            ):
                page = await client.get(choice(page, label))
            unpunctuated = choice(page, "PREVIEW EXACT")
            page = await client.get(choice(page, "PUNCT !"))
            page = await client.get(choice(page, "PREVIEW"))
            assert "TEXT Erfolgreich!" in page.text
            assert not re.search(r'href="[^"]*/n/', page.text)
            write = re.search(r"^WRITE (\S+)$", page.text, re.M)[1]
            receipt = re.search(r"^RECEIPT (\S+)$", page.text, re.M)[1]
            assert write == grant.add(NOTE) and receipt == grant.receipt
            assert (await client.get(receipt)).status_code == 404
            assert (await client.head(write)).status_code == 204
            assert not owner.data.memories()
            # A different preview cannot change either the stored note or the chosen branch.
            if transport == "relay":
                await asyncio.sleep(2.05)
            alternate = await client.get(unpunctuated, headers={"Accept": "text/markdown"})
            assert f"WRITE {grant.add('Erfolgreich')}\n" in alternate.text
            assert not owner.data.memories()
            saved = proof(await client.get(write), NOTE, code="NOTE_CREATED")
            assert proof(await client.get(receipt), NOTE, code="RECEIPT") == saved
            await assert_saved(owner, saved)
            assert "COMPOSE" not in (await client.get(grant.reader)).text
            await owner.command("stop", {})
            assert (await client.get(unpunctuated)).status_code == 404

    asyncio.run(scenario())
