"""Simulate overlapping browser GETs and live computer replies entirely inside one ASGI loop."""

import asyncio
import json
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from pcp import desktop_relay as relay
from pcp.identifiers import generate_cap, generate_nonce, hash_cap
from pcp.link import gateway

ORIGIN = "https://relay.example"
BASE = ORIGIN + relay.SESSION_PREFIX + "/"


class Computer:
    """Hold device replies until the test has submitted all competing requests."""

    def __init__(self):
        self.inbox = asyncio.Queue()
        self.outbox = asyncio.Queue()
        self.writer = BASE + generate_cap()

    def send(self, **frame):
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(frame)})

    async def message(self):
        message = await self.outbox.get()
        assert message["type"] == "websocket.send", message
        return json.loads(message["text"])

    async def open(self):
        self.inbox.put_nowait({"type": "websocket.connect"})
        assert (await self.outbox.get())["subprotocol"] == relay.SEARCH_PROTOCOL
        self.send(t="open", ttl=300, verifier=hash_cap(self.writer.rsplit("/", 1)[1]))
        hello = await self.message()
        assert hello["t"] == "ready"
        self.root = BASE + hello["cap"]
        landing = asyncio.create_task(self.client.get(self.root))
        read = await self.message()
        assert read["node"] == "root"
        self.send(
            id=read["id"],
            lines=["Synthetic directories"],
            links=[{"label": f"DIR Folder {i}", "node": f"dir_{i}"} for i in range(9)],
        )
        result = await landing
        self.links = re.findall(r'<a href="([^"]+)">OPEN \d+</a>', result.text)
        assert len(set(self.links)) == len(self.links) == 9
        assert all(link.startswith(self.root + "/") for link in self.links)

    async def hold(self, links):
        jobs = [asyncio.create_task(self.client.get(url)) for url in links]
        # All requests reach the relay before a single device response is released.
        await asyncio.sleep(0)
        first = [await self.message() for _ in range(4)]
        assert self.outbox.empty(), "More than four simultaneous reads reached the device"
        assert not [job.result().status_code for job in jobs if job.done()]
        return jobs, first

    async def batch(self, revision):
        jobs, batch = await self.hold(self.links)
        remaining = len(jobs)
        while batch:
            for read in reversed(batch):
                assert read["t"] == "read"
                self.send(id=read["id"], lines=[revision + read["node"]], links=[])
            remaining -= len(batch)
            batch = [await self.message() for _ in range(min(remaining, 4))]
        for i, response in enumerate(await asyncio.gather(*jobs)):
            assert response.status_code == 200 and revision + f"dir_{i}" in response.text
            assert "no-store" in response.headers["cache-control"]
            assert self.writer not in response.text


@asynccontextmanager
async def computer(app=None):
    app = app or relay.desktop_relay(ORIGIN)
    peer = Computer()
    scope = {
        "type": "websocket",
        "scheme": "wss",
        "path": relay.SESSION_CONNECT,
        "raw_path": relay.SESSION_CONNECT.encode(),
        "subprotocols": [relay.SEARCH_PROTOCOL, relay.PROTOCOL],
        "client": ("127.0.0.1", 1),
        "headers": [],
    }
    socket = asyncio.create_task(app(scope, peer.inbox.get, peer.outbox.put))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), trust_env=False) as peer.client:
        try:
            async with asyncio.timeout(5):
                await peer.open()
                yield peer
        finally:
            peer.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})
            await asyncio.wait_for(socket, 2)


def test_nine_parallel_directory_reads_repeat_and_respect_the_rate_window(monkeypatch):
    async def scenario():
        now = 100.0
        # Freeze only the rolling-window clock, never asyncio's timeout clock.
        monkeypatch.setattr(gateway, "time", SimpleNamespace(monotonic=lambda: now))
        async with computer() as peer:
            await peer.batch("first-")
            await peer.batch("fresh-")
            oldest = peer.links[0]
            job = asyncio.create_task(peer.client.get(oldest))
            read = await peer.message()
            assert read["node"] == "dir_0"
            peer.send(id=read["id"], lines=["twentieth"], links=[])
            assert "twentieth" in (await job).text
            limited = await peer.client.get(oldest)
            assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
            assert peer.outbox.empty() and (await peer.client.head(oldest)).status_code == 204
            now += 2.1
            refresh = asyncio.create_task(peer.client.get(peer.root))
            root = await peer.message()
            peer.send(
                id=root["id"],
                lines=["Updated listing"],
                links=[{"label": "DIR New", "node": "another_dir"}],
            )
            assert "Updated listing" in (await refresh).text
            # Links from the older listing still refer to the same live device nodes.
            await peer.batch("again-")

    asyncio.run(scenario())


def test_late_answer_to_cancelled_get_keeps_other_readers_and_old_handles_alive():
    async def scenario():
        async with computer() as peer:
            abandoned = asyncio.create_task(peer.client.get(peer.links[0]))
            first = await peer.message()
            live = asyncio.create_task(peer.client.get(peer.links[1]))
            second = await peer.message()
            abandoned.cancel()
            with pytest.raises(asyncio.CancelledError):
                await abandoned
            peer.send(id=first["id"], lines=["obsolete"], links=[])
            peer.send(id=second["id"], lines=["still available"], links=[])
            result = await live
            assert result.status_code == 200 and "still available" in result.text
            assert "obsolete" not in result.text
            await peer.batch("retry-")

    asyncio.run(scenario())


def test_cancelled_device_work_still_occupies_its_slot_until_the_late_reply():
    async def scenario():
        async with computer() as peer:
            jobs, batch = await peer.hold(peer.links[:4])
            abandoned = jobs.pop(0)
            abandoned.cancel()
            with pytest.raises(asyncio.CancelledError):
                await abandoned
            waiting = asyncio.create_task(peer.client.get(peer.links[4]))
            await asyncio.sleep(0)
            assert peer.outbox.empty() and not waiting.done()
            first = next(read for read in batch if read["node"] == "dir_0")
            peer.send(id=first["id"], lines=["obsolete"], links=[])
            resumed = await peer.message()
            assert resumed["node"] == "dir_4"
            peer.send(id=resumed["id"], lines=["fresh"], links=[])
            for other in batch:
                if other != first:
                    peer.send(id=other["id"], lines=["peer"], links=[])
            assert "fresh" in (await waiting).text
            assert all(response.status_code == 200 for response in await asyncio.gather(*jobs))

    asyncio.run(scenario())


def test_slow_device_reply_is_dropped_without_poisoning_a_same_link_retry(monkeypatch):
    async def scenario():
        async with computer() as peer:
            target = peer.links[0]
            with monkeypatch.context() as patch:
                patch.setattr(relay, "WAIT", 0.1)
                slow = asyncio.create_task(peer.client.get(target))
                missed = await peer.message()
                assert (await slow).status_code == 504
            other = asyncio.create_task(peer.client.get(peer.links[1]))
            read = await peer.message()
            peer.send(id=read["id"], lines=["other directory"], links=[])
            response = await other
            assert response.status_code == 200 and "other directory" in response.text
            retry = asyncio.create_task(peer.client.get(target))
            fresh = await peer.message()
            assert fresh["node"] == missed["node"] and fresh["id"] != missed["id"]
            peer.send(id=missed["id"], lines=["obsolete"], links=[])
            peer.send(id=fresh["id"], lines=["current directory"], links=[])
            result = await retry
            assert result.status_code == 200 and "current directory" in result.text
            assert "obsolete" not in result.text

    asyncio.run(scenario())


def test_queue_wait_timeout_never_hits_device_or_ends_share(monkeypatch):
    async def scenario():
        monkeypatch.setattr(relay, "QUEUE_WAIT", 0.1)
        async with computer() as peer:
            jobs, batch = await peer.hold(peer.links[:4])
            limited = await peer.client.get(peer.links[4])
            assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
            assert peer.outbox.empty() and all(not job.done() for job in jobs)
            for read in batch:
                peer.send(id=read["id"], lines=["valid"], links=[])
            assert all(response.status_code == 200 for response in await asyncio.gather(*jobs))
            retry = asyncio.create_task(peer.client.get(peer.links[4]))
            late = await peer.message()
            assert late["node"] == "dir_4"
            peer.send(id=late["id"], lines=["retried"], links=[])
            assert (await retry).status_code == 200 and peer.outbox.empty()

    asyncio.run(scenario())


def test_saturation_never_queues_direct_commands_or_receipts():
    async def scenario():
        async with computer() as peer:
            jobs, batch = await peer.hold(peer.links[:4])
            nonce = generate_nonce()
            for url in (
                peer.root + f"/n/{nonce}/b/files/find/example",
                peer.writer + f"/n/{nonce}/b/note/add/example",
                peer.writer + f"/receipt/{nonce}",
            ):
                assert (await peer.client.get(url)).status_code == 429
            assert peer.outbox.empty()
            for read in batch:
                peer.send(id=read["id"], lines=["valid"], links=[])
            assert all(response.status_code == 200 for response in await asyncio.gather(*jobs))

    asyncio.run(scenario())


def test_queue_respects_its_bound_releases_cancelled_slots_and_stops_with_its_share():
    async def scenario():
        async with computer() as peer:
            jobs, _ = await peer.hold(peer.links[:4])
            waiting = [asyncio.create_task(peer.client.get(url)) for url in (peer.links * 2)[:12]]
            await asyncio.sleep(0)
            assert not any(job.done() for job in waiting)
            assert (await peer.client.get(peer.links[0])).status_code == 429
            cancelled = waiting.pop()
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            waiting.append(asyncio.create_task(peer.client.get(peer.links[0])))
            await asyncio.sleep(0)
            assert not waiting[-1].done()
            assert peer.outbox.empty()
            peer.send(t="stop")
            assert all(response.status_code == 404 for response in await asyncio.gather(*jobs, *waiting))
            assert (await peer.client.get(peer.links[0])).status_code == 404

    asyncio.run(scenario())


def test_unknown_answer_ids_are_not_treated_as_cancelled_reads():
    async def scenario():
        async with computer() as peer:
            job = asyncio.create_task(peer.client.get(peer.links[0]))
            read = await peer.message()
            unknown = generate_nonce()
            assert unknown != read["id"]
            peer.send(id=unknown, lines=["unsolicited"], links=[])
            assert (await job).status_code == 404
            assert (await peer.client.head(peer.root)).status_code == 404

    asyncio.run(scenario())


def test_global_queue_is_bounded_and_disconnect_does_not_invalidate_another_share():
    async def scenario():
        app = relay.desktop_relay(ORIGIN)
        async with computer(app) as a, computer(app) as b, computer(app) as other:
            first, _ = await a.hold((a.links * 2)[:16])
            second, _ = await b.hold((b.links * 2)[:16])
            assert (await other.client.get(other.links[0])).status_code == 429
            assert other.outbox.empty()
            for peer in (a, b):
                peer.inbox.put_nowait({"type": "websocket.disconnect", "code": 1001})
            assert all(response.status_code == 404 for response in await asyncio.gather(*first, *second))
            await other.batch("separate-")

    asyncio.run(scenario())


def test_nine_directory_reads_survive_four_slots_delayed_beyond_two_seconds():
    async def scenario():
        async with computer() as peer:
            jobs, batch = await peer.hold(peer.links)
            # Exercise the former two-second cutoff with the real async timer.
            # No stale listing can satisfy one of the waiting requests.
            await asyncio.sleep(2.3)
            assert all(not job.done() for job in jobs)
            remaining = len(jobs)
            while batch:
                for read in reversed(batch):
                    peer.send(id=read["id"], lines=["Correct " + read["node"]], links=[])
                remaining -= len(batch)
                batch = [await peer.message() for _ in range(min(remaining, 4))]
            for i, page in enumerate(await asyncio.gather(*jobs)):
                assert page.status_code == 200 and f"Correct dir_{i}" in page.text

    asyncio.run(scenario())


def test_time_spent_queueing_is_deducted_from_the_total_read_deadline(monkeypatch):
    async def scenario():
        now = 100.0
        monkeypatch.setattr(relay, "time", SimpleNamespace(monotonic=lambda: now, time=relay.time.time))
        # Simulate the passage of time without changing the asyncio clock.
        monkeypatch.setattr(relay, "NAVIGATION_BUDGET", 4.5)
        async with computer() as peer:
            jobs, batch = await peer.hold(peer.links[:4])
            extra = asyncio.create_task(peer.client.get(peer.links[4]))
            await asyncio.sleep(0)
            assert not extra.done() and peer.outbox.empty()
            now += 4.4
            for read in batch:
                peer.send(id=read["id"], lines=["done"], links=[])
            assert all(r.status_code == 200 for r in await asyncio.gather(*jobs))
            late = await peer.message()
            assert (await asyncio.wait_for(extra, 1.5)).status_code == 504
            peer.send(id=late["id"], lines=["discard me"], links=[])
            retry = asyncio.create_task(peer.client.get(peer.links[4]))
            fresh = await peer.message()
            peer.send(id=fresh["id"], lines=["latest"], links=[])
            result = await retry
            assert "latest" in result.text and "discard me" not in result.text

    asyncio.run(scenario())
