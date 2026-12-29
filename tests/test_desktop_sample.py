"""First-run sample shares on loopback only, with and without a relay."""

import asyncio
import re
import time
from contextlib import nullcontext
from unittest.mock import AsyncMock

import httpx
import pytest
from test_desktop import assert_handoff, link, relay

from pcp import desktop

SAMPLE = {"sample": True, "ttl": 300}
ACCEPT = {"accepted": True, "version": "0.7.0"}


@pytest.mark.parametrize("transport", ["local", "relay"])
def test_fjord_sample_is_ephemeral_and_detached_from_both_stores(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        await owner.command("acknowledge_safety", ACCEPT)
        await owner.command("add_memory", {"text": "PRIVATE_PERSONAL"})
        project = await owner.command("create_project", {"name": "PRIVATE_PROJECT"})
        for n in (1, 2):
            key = await owner.command("add_memory", {"text": f"PRIVATE_NOTE_{n}", "pinned": True})
            assert key == str(n)
        endpoint = relay() if transport == "relay" else nullcontext("local")
        async with (
            endpoint as url,
            owner.listen(),
            httpx.AsyncClient(follow_redirects=False, trust_env=False) as client,
        ):
            await owner.command("set_relay", {"relay": url})
            before = await owner.command("state", {})
            session = await owner.command("start", SAMPLE)
            assert session["sample"] is True and not session["write"] and not session["allow_note"]
            assert owner.share.data is None and owner.share.writer is None
            assert 295 <= session["expires"] - time.time() <= 300
            base, code = session["url"], session["sample_code"]
            assert base.startswith("http://127.0.0.1:")
            assert re.fullmatch("FJ-[A-F0-9]{8}", code)
            prompt = session["prompt"]
            assert_handoff(owner, session)
            assert all(t in prompt for t in ("ACCESS READ ONLY", "Project Fjord", "note ID", "approval code"))
            assert not any(t in prompt for t in ("€470", "€437", code, "note.2", "PRIVATE_"))
            assert (await owner.command("state", {"brief": True}))["session"] == session

            entry = await client.get(base)
            assert "Project Fjord" in entry.text and "MEMORY COVERAGE COMPLETE" in entry.text
            proposal, decision = (link(entry, f"MEMORY {i}") for i in (1, 2))
            draft = await client.get(proposal)
            approved = await client.get(decision)
            assert "€470" in draft.text and "rejected" in draft.text
            assert all(t in approved.text for t in ("note.2", "TYPE decision", "€437", code))
            listing = await client.get(link(entry, "AGENT MEMORY"))
            assert "2 / 2" in listing.text
            scope = re.search(r"Find: B(/n/[^/]+/b/memory/find/)\{text\}", entry.text)[1]
            lookup = await client.get(base + scope + "PRIVATE")
            for page in (entry, draft, approved, listing, lookup):
                assert page.status_code == 200 and "ACCESS READ ONLY" in page.text
                assert not any(t in page.text for t in ("PRIVATE_", "PINNED", "NONCE:", "COMPOSE"))
            for suffix in ("/files", "/mem_2", "/write", "/n/ABCDEFGHIJKLMNOP/b/note/add/Injected"):
                assert (await client.get(base + suffix)).status_code == 404
            with pytest.raises(ValueError):
                await owner.command("review_note", {"draft": "Injected"})
            with pytest.raises(ValueError):
                await owner.command("save_note", {"review_id": "Injected"})
            await owner.command("stop", {})
            for expired in (base, proposal, decision):
                assert (await client.get(expired)).status_code == 404
            assert await owner.command("state", {}) == before

            second = await owner.command("start", SAMPLE)
            assert second["url"] != base and second["sample_code"] != code
            assert (await client.get(second["url"] + decision.removeprefix(base))).status_code == 404
            owner.share.deadline = time.monotonic() - 1
            assert (await owner.command("state", {"brief": True}))["session"] is None
            assert (await client.get(second["url"])).status_code == 404
            assert owner.projects.current["id"] == project["id"]
            assert await owner.command("state", {}) == before
            await owner.command("select_project", {"id": None})
            assert owner.data.memories() == [{"id": "1", "text": "PRIVATE_PERSONAL"}]

    asyncio.run(scenario())


def test_sample_consent_and_no_permission_inheritance(tmp_path, monkeypatch):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        connect = AsyncMock(side_effect=OSError("Synthetic offline relay"))
        monkeypatch.setattr(desktop.Share, "connect", connect)
        with pytest.raises(ValueError, match="Acknowledge"):
            await owner.command("start", SAMPLE)
        await owner.command("acknowledge_safety", ACCEPT)
        with pytest.raises(ValueError, match="Relay Terms"):
            await owner.command("start", SAMPLE)
        connect.assert_not_awaited()
        await owner.command("accept_relay_terms", {"accepted": True, "version": desktop.RELAY_TERMS_VERSION})
        with pytest.raises(ValueError, match="Connection failed"):
            await owner.command("start", SAMPLE)
        connect.assert_awaited_once_with(desktop.DEFAULT_RELAY)
        assert owner.share is None
        await owner.command("set_relay", {"relay": "local"})
        for invalid in (
            {"sample": True},
            {**SAMPLE, "sample": 1},
            {**SAMPLE, "sample": False},
            {**SAMPLE, "ttl": 300.0},
            {**SAMPLE, "ttl": 900},
            {**SAMPLE, "project_id": None},
            {**SAMPLE, "memories": ["1"]},
            {**SAMPLE, "files": []},
            {**SAMPLE, "write": True},
            {**SAMPLE, "allow_note": True},
            {**SAMPLE, "screen": "private"},
            {**SAMPLE, "computer": True},
            {**SAMPLE, "terminal": True},
            {**SAMPLE, "collaborate": True},
        ):
            with pytest.raises(ValueError, match="Project Fjord"):
                await owner.command("start", invalid)
        with pytest.raises(ValueError, match="Project Fjord"):
            await owner.command("preview", SAMPLE)
        assert owner.share is None

    asyncio.run(scenario())
