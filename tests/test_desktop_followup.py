"""Follow links like a web reader. No desktop or real capture source is used."""

import asyncio
import base64
import re
import time
from html import unescape
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image
from test_desktop import assert_handoff, link
from test_desktop_notes import BOTH, proof, running
from test_desktop_session import share

from pcp import desktop, desktop_screen

EXPECTED = "Erfolg"
KEYS = ("COMPOSE", "CUSTOM WORD", "LETTER E", "LETTER r", "LETTER f", "LETTER o", "LETTER l", "LETTER g")
VERIFIED = "SAVED AND VERIFIED"


def controls(response):
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    return {
        unescape(caption).partition(" · ")[0]: unescape(href)
        for href, caption in re.findall(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>([^<]+)</a>', response.text)
    }


def offered(response, label):
    url = controls(response)[label]
    assert url.startswith("http://127.0.0.1:")
    return url


async def follow(client, page, *labels):
    for label in labels:
        page = await client.get(offered(page, label))
    return page


async def inert(client, url):
    for method, headers in [
        ("HEAD", {}),
        ("GET", {"Purpose": "preview"}),
        ("GET", {"Sec-Purpose": "prefetch"}),
        ("GET", {"User-Agent": "Slackbot"}),
    ]:
        response = await client.request(method, url, headers=headers)
        assert response.status_code == 204 and not response.content
    assert (await client.post(url)).status_code == 405


def image(color):
    return desktop_screen._jpeg(Image.new("RGB", (10, 8), color))


@BOTH
@pytest.mark.parametrize("write", [False, True])
@pytest.mark.parametrize("kind", ["display", "window"])
def test_next_frame_changes_addresses_without_capturing(tmp_path, monkeypatch, transport, write, kind):
    async def scenario():
        layout = ((0, 0, 10, 8), (10, 0, 10, 8))
        sources = [desktop_screen.Screen("Synthetic " + str(i), layout, i) for i in range(2)]
        choices = AsyncMock(return_value=sources)
        blocked = AsyncMock(side_effect=AssertionError("Unselected capture provider"))
        monkeypatch.setattr(desktop, "screens", choices if kind == "display" else blocked)
        monkeypatch.setattr(desktop, "windows", choices if kind == "window" else blocked)
        frames = [image(color) for color in ("gray", "red", "blue", "blue")]
        capture = Mock(side_effect=frames)
        monkeypatch.setattr(desktop_screen, "_capture", capture)
        async with running(tmp_path, transport) as (owner, client):
            _, selected = await owner.command("screens", {"kind": kind})
            await owner.command("screen_preview", {"id": selected["id"]})
            session = await owner.command("start", dict(screen=selected["id"], ttl=300, write=write))
            assert session["liveScreen"] and session["write"] == write
            base = assert_handoff(owner, session, scope=f"my shared {kind} in Freebotter")
            assert "Synthetic" not in session["prompt"]
            assert base.startswith("http://127.0.0.1:")
            root = await client.get(base)
            assert ("selected window only" if kind == "window" else "selected display") in root.text
            now = offered(root, "SCREEN NOW")
            next_frame = offered(root, "NEXT FRAME")
            check = offered(root, "FRAME CHECK")
            await inert(client, now)
            await inert(client, next_frame)
            await inert(client, check)
            assert "No capture verified" in (await client.get(check)).text
            capture.assert_called_once_with(layout, 1)
            first = await client.get(now)
            assert (
                first.headers["content-type"] == "image/jpeg" and "no-store" in first.headers["cache-control"]
            )
            assert first.content == base64.b64decode(frames[1])
            first_report = await client.get(check)
            assert "CAPTURED_AT " in first_report.text and "First capture" in first_report.text
            refreshed = await client.get(next_frame)
            later = offered(refreshed, "SCREEN NOW")
            following = offered(refreshed, "NEXT FRAME")
            next_check = offered(refreshed, "FRAME CHECK")
            assert next_check != check and "No capture verified" in (await client.get(next_check)).text
            assert now != later and next_frame != following and capture.call_count == 2
            for address in (later, following):
                assert re.search(r"/s/[A-Za-z0-9_-]{16}$", address)
            second = await client.get(later)
            assert second.content == base64.b64decode(frames[2]) and first.content != second.content
            second_report = await client.get(next_check)
            assert "CAPTURED_AT " in second_report.text and "Image bytes changed" in second_report.text
            assert "First capture" in (await client.get(check)).text
            latest = await client.get(following)
            assert offered(latest, "SCREEN NOW") != later and offered(latest, "NEXT FRAME") != following
            assert capture.call_count == 3
            # Reopening an older image requests a fresh frame, and updates only its matching check.
            assert (await client.get(now)).content == second.content
            assert "Same image bytes as the previous capture" in (await client.get(check)).text
            assert "Image bytes changed" in (await client.get(next_check)).text
            choices.assert_awaited_once()
            blocked.assert_not_awaited()
            assert capture.call_count == 4 and all(c.args == (layout, 1) for c in capture.call_args_list)
            assert not owner.data.memories() and owner.share.public().get("writes", 0) == 0
            assert await owner.command("stop", {})
            for address in (now, next_frame, check, later, following, next_check):
                assert (await client.get(address)).status_code == 404
            assert capture.call_count == 4

    asyncio.run(scenario())


@BOTH
def test_still_is_only_the_selected_image(tmp_path, monkeypatch, transport):
    async def scenario():
        still = desktop_screen.Screen("Synthetic still", (), 0)
        portal = AsyncMock(return_value=image("green"))
        monkeypatch.setattr(desktop, "screens", AsyncMock(return_value=[still]))
        monkeypatch.setattr(desktop_screen, "_portal", portal)
        async with running(tmp_path, transport) as (owner, client):
            (selected,) = await owner.command("screens", {})
            await owner.command("screen_preview", {"id": selected["id"]})
            session = await owner.command("start", dict(screen=selected["id"], ttl=300))
            assert not session["liveScreen"] and session["url"].startswith("http://127.0.0.1:")
            assert_handoff(owner, session, scope="my shared screenshot in Freebotter")
            root = await client.get(session["url"])
            assert set(controls(root)).isdisjoint({"NEXT FRAME", "SCREEN NOW", "FRAME CHECK"})
            assert "fixed image" in root.text
            address = link(root, "SCREEN")
            first = await client.get(address)
            second = await client.get(address)
            assert first.content == second.content == base64.b64decode(portal.return_value)
            portal.assert_awaited_once()

    asyncio.run(scenario())


@BOTH
def test_follow_exact_word_review_and_confirm_once(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        async with share(tmp_path, transport, owner) as (client, reader, writer):
            assert "COMPOSE" not in controls(await client.get(reader))
            typed = await follow(client, await client.get(writer), *KEYS)
            preview = await follow(client, typed, "PREVIEW EXACT")
            assert "TEXT Erfolg\n" in preview.text and "CONFIRM SAVE" not in controls(preview)
            review = await follow(client, preview, "SAVE NOTE")
            assert EXPECTED in review.text and VERIFIED not in review.text
            confirm = offered(review, "CONFIRM SAVE")
            await inert(client, confirm)
            assert confirm.startswith(writer + "/")
            assert (await client.get(confirm.replace(writer, reader, 1))).status_code == 404
            assert owner.data.memories() == [] and owner.share.public()["writes"] == 0
            one, two = await asyncio.gather(client.get(confirm), client.get(confirm))
            for result in (one, two):
                assert result.headers["content-type"].startswith("text/html")
                assert VERIFIED in result.text and "note.1" in result.text and EXPECTED in result.text
            receipt = offered(one, "RECEIPT")
            assert offered(two, "RECEIPT") == receipt
            assert proof(await client.get(receipt), EXPECTED, code="RECEIPT") == {"id": "1", "note": EXPECTED}
            assert owner.data.memories() == [{"id": "1", "text": EXPECTED}]
            assert owner.share.public()["writes"] == 1
            assert await owner.command("stop", {})
            assert (await client.get(confirm)).status_code == 404
            assert (await client.get(receipt)).status_code == 404

    asyncio.run(scenario())


@BOTH
def test_prefetched_alternative_cannot_change_exact_save(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        async with share(tmp_path, transport, owner) as (client, _, writer):
            typed = await follow(client, await client.get(writer), *KEYS)
            exact = await follow(client, typed, "PREVIEW EXACT", "SAVE NOTE")
            automatic = await follow(client, typed, "PREVIEW", "SAVE NOTE")
            assert EXPECTED + "." in automatic.text
            assert not owner.data.memories()
            approved = offered(exact, "CONFIRM SAVE")
            alternative = offered(automatic, "CONFIRM SAVE")
            assert approved != alternative
            saved = await client.get(approved)
            assert VERIFIED in saved.text
            rejected = await client.get(alternative)
            assert rejected.status_code == 409 and VERIFIED not in rejected.text
            receipt = await client.get(offered(saved, "RECEIPT"))
            assert proof(receipt, EXPECTED, code="RECEIPT")["id"] == "1"
            assert owner.share.public()["writes"] == 1 and owner.data.memories() == [
                {"id": "1", "text": EXPECTED}
            ]

    asyncio.run(scenario())


@BOTH
def test_expired_review_cannot_write_after_new_share(tmp_path, transport):
    async def scenario():
        async with running(tmp_path, transport) as (owner, client):
            state = await owner.command("start", {"write": True, "ttl": 300})
            writer = state["prompt"].splitlines()[-1]
            assert writer.startswith("http://127.0.0.1:")
            review = await follow(client, await client.get(writer), *KEYS, "PREVIEW EXACT", "SAVE NOTE")
            confirm = offered(review, "CONFIRM SAVE")
            owner.share.deadline = time.monotonic() - 1
            assert (await owner.command("state", {"brief": True}))["session"] is None
            assert (await client.get(confirm)).status_code == 404
            other = await owner.command("start", {"write": True, "ttl": 300})
            fresh = other["prompt"].splitlines()[-1]
            assert fresh != writer and fresh.startswith("http://127.0.0.1:")
            assert (await client.get(confirm.replace(writer, fresh, 1))).status_code >= 400
            assert owner.data.memories() == [] and owner.share.public()["writes"] == 0

    asyncio.run(scenario())


@BOTH
def test_failed_readback_never_shows_success_or_repeats_write(tmp_path, transport, monkeypatch):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        async with share(tmp_path, transport, owner) as (client, _, writer):
            review = await follow(client, await client.get(writer), *KEYS, "PREVIEW EXACT", "SAVE NOTE")
            confirm = offered(review, "CONFIRM SAVE")
            verify = Mock(return_value=False)
            monkeypatch.setattr(owner.data, "verify_memory", verify)
            for _ in range(2):
                response = await client.get(confirm)
                assert response.status_code == 503 and VERIFIED not in response.text
            verify.assert_called_once_with("1", EXPECTED)
            assert owner.data.memories() == [{"id": "1", "text": EXPECTED}]
            assert owner.share.public()["unverified"]

    asyncio.run(scenario())


async def short_review(client, writer):
    page = await follow(
        client, await client.get(writer), "COMPOSE", "CUSTOM WORD", "LETTER E", "PREVIEW EXACT"
    )
    review = offered(page, "SAVE NOTE")
    return review, offered(await client.get(review), "CONFIRM SAVE")


@BOTH
def test_review_and_confirmation_tokens_are_not_interchangeable(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        async with share(tmp_path, transport, owner) as (client, _, writer):
            review, confirm = await short_review(client, writer)
            review_path, review_token = review.rsplit("/", 1)
            confirm_path, confirm_token = confirm.rsplit("/", 1)
            for bad in (
                review_path + "/" + confirm_token,
                confirm_path + "/" + review_token,
                confirm + "x",
                confirm_path + "/invalid",
            ):
                result = await client.get(bad)
                assert result.status_code == 404 and VERIFIED not in result.text
            assert not owner.data.memories() and owner.share.public()["writes"] == 0
            saved = await client.get(confirm)
            assert VERIFIED in saved.text and owner.data.memories() == [{"id": "1", "text": "E"}]

    asyncio.run(scenario())


@BOTH
def test_confirmation_rejects_untrusted_request_context_and_ignores_attribution(tmp_path, transport):
    async def scenario():
        owner = desktop.Desktop(tmp_path / "owner")
        async with share(tmp_path, transport, owner) as (client, _, writer):
            _, confirm = await short_review(client, writer)
            for headers in [
                {"Origin": "https://other.example"},
                {"Cookie": "example=true"},
                {"Authorization": "Bearer example"},
                {"Sec-Fetch-Site": "cross-site"},
                {"Sec-Fetch-Dest": "image"},
            ]:
                assert (await client.get(confirm, headers=headers)).status_code == 403
            for extra in (
                "?note=changed",
                "?utm_source=chatgpt.com&note=changed",
                "?utm_source=chatgpt.com&utm_source=duplicate",
            ):
                assert (await client.get(confirm + extra)).status_code == 400
            assert not owner.data.memories() and owner.share.public()["writes"] == 0
            saved = await client.get(confirm, params={"utm_source": "chatgpt.com"})
            assert VERIFIED in saved.text and "utm_source" not in saved.text
            assert proof(await client.get(offered(saved, "RECEIPT")), "E", code="RECEIPT")["id"] == "1"
            assert owner.data.memories() == [{"id": "1", "text": "E"}] and owner.share.public()["writes"] == 1

    asyncio.run(scenario())
