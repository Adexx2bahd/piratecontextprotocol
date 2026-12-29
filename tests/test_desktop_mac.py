"""Private socket messages only. Never open a picker, screen, subprocess or TCP listener."""

import asyncio
import base64
import os
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from pcp import desktop
from pcp import desktop_screen as screen
from pcp import desktop_window_mac as mac

FRAME = b"\xff\xd8\xffsynthetic\n2 ready 0\n\xff\xd9"
UPDATED = FRAME.replace(b"synthetic", b"second")
LATEST = FRAME.replace(b"synthetic", b"third")
FD = "FREEBOTTER_CAPTURE_FD"
UNIX = hasattr(socket, "AF_UNIX") and os.name != "nt"


@pytest.fixture(autouse=True)
def native(monkeypatch):
    monkeypatch.delenv(FD, raising=False)
    for module in (mac, screen):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(screen, "platform", SimpleNamespace(mac_ver=lambda: ("14.0",)))
    for name in ("_displays", "_capture", "_mac_displays", "_permissions", "_portal"):
        monkeypatch.setattr(screen, name, Mock(side_effect=AssertionError(f"Unexpected {name} call")))
    monkeypatch.setattr(desktop.Share, "connect", AsyncMock(side_effect=AssertionError("No relay")))


class MemoryWriter:
    """On Windows socketpair uses TCP. Use two directly connected readers there."""

    def __init__(self, peer):
        self.peer = peer
        self.closing = False

    def write(self, data):
        self.peer.feed_data(data)

    def close(self):
        self.closing = True
        self.peer.feed_eof()

    def is_closing(self):
        return self.closing

    def get_extra_info(self, name):
        return None

    async def drain(self):
        await asyncio.sleep(0)

    async def wait_closed(self):
        pass


class Host:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    async def expect(self, request):
        assert await self.reader.readline() == (request + "\n").encode()

    def reply(self, key, payload=FRAME, status="ok"):
        self.writer.write(f"{key} {status} {len(payload)}\n".encode() + payload)

    async def exchange(self, coro, request, payload=FRAME, status="ok"):
        operation = asyncio.create_task(coro)
        await self.expect(request)
        self.reply(int(request.split()[0]), payload, status)
        return await operation


@asynccontextmanager
async def pair():
    if UNIX:
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        host = Host(*await asyncio.open_connection(sock=server))
        bridge = mac.CaptureBridge(*await asyncio.open_connection(sock=client, limit=128))
    else:
        sent, received = asyncio.StreamReader(), asyncio.StreamReader(limit=128)
        host = Host(sent, MemoryWriter(received))
        bridge = mac.CaptureBridge(received, MemoryWriter(sent))
    try:
        async with asyncio.timeout(8):
            yield bridge, host
    finally:
        await bridge.shutdown()
        host.writer.close()
        await host.writer.wait_closed()


def image(raw):
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode()


async def started(bridge, host):
    picker = mac.Picker("window", bridge)
    assert await host.exchange(picker.preview(), "1 window") == image(FRAME)
    await host.exchange(picker.start(), "1 start", b"", "ready")
    return picker


@pytest.mark.skipif(not UNIX, reason="Inherited Unix sockets on macOS and Linux")
def test_from_parent_consumes_descriptor_and_ping_never_captures(monkeypatch, tmp_path):
    async def scenario():
        client, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        client.set_inheritable(True)
        fd = client.detach()
        monkeypatch.setenv(FD, str(fd))
        bridge = await mac.CaptureBridge.from_parent()
        host = Host(*await asyncio.open_connection(sock=peer))
        try:
            assert FD not in os.environ and not os.get_inheritable(fd)
            assert await mac.CaptureBridge.from_parent() is None
            owner = desktop.Desktop(tmp_path)
            owner.capture_bridge = bridge
            async with asyncio.timeout(5):
                result = await host.exchange(owner.command("capture_status", {}), "1 ping", b"", "ready")
                assert result == {"bridge": True} and not owner.screens
                assert not bridge.pending
                await bridge.shutdown()
                assert await host.reader.read() == b""
        finally:
            await bridge.shutdown()
            host.writer.close()
            await host.writer.wait_closed()

    asyncio.run(scenario())


def test_missing_invalid_or_unavailable_descriptor_never_falls_back(monkeypatch):
    async def scenario():
        assert await mac.CaptureBridge.from_parent() is None
        fake = Mock(side_effect=OSError("private path"))
        monkeypatch.setattr(mac, "socket", SimpleNamespace(socket=fake))
        for value in ("", "0", "2", "-1", "1234567890", "wrong"):
            monkeypatch.setenv(FD, value)
            assert await mac.CaptureBridge.from_parent() is None and FD not in os.environ
        fake.assert_not_called()
        monkeypatch.setenv(FD, "77")
        assert await mac.CaptureBridge.from_parent() is None
        fake.assert_called_once_with(fileno=77)
        with pytest.raises(ValueError):
            mac.Picker("other")
        for options in (screen.windows, screen.screens):
            (choice,) = await options()
            with pytest.raises(ValueError) as error:
                await choice.preview()
            assert str(error.value) == mac.DISCONNECTED
            assert not choice.ready

    asyncio.run(scenario())


@pytest.mark.skipif(not UNIX, reason="Requires native Unix sockets")
def test_wrong_descriptor_type_rejected(monkeypatch):
    async def scenario():
        client, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        with peer:
            monkeypatch.setenv(FD, str(client.detach()))
            assert await mac.CaptureBridge.from_parent() is None

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["window", "display"])
def test_one_preview_and_start_for_multiple_frames(kind):
    async def scenario():
        async with pair() as (bridge, host):
            (picker,) = await (screen.windows if kind == "window" else screen.screens)()
            picker.bridge = bridge
            assert picker.picker and picker.live and picker.kind == kind and kind in picker.label
            for action in (picker.start, picker.read):
                with pytest.raises(ValueError):
                    await action()
            assert await host.exchange(picker.preview(), "1 " + kind) == image(FRAME)
            assert picker.ready and "selected" in picker.label
            with pytest.raises(ValueError):
                await picker.read()
            await host.exchange(picker.start(), "1 start", b"", "ready")
            for raw in (UPDATED, LATEST):
                result = await host.exchange(picker.read(), "1 frame", raw)
                assert result == {"mime": "image/jpeg", "data": base64.b64encode(raw).decode()}
            await screen.close_sources([picker, None])
            await picker.close()
            await host.expect("1 close")
            assert not picker.ready and not bridge.pending
            with pytest.raises(ValueError):
                await picker.read()
            await host.exchange(bridge.request(bridge.new_id(), "ping"), "2 ping", b"", "ready")

    asyncio.run(scenario())


def test_incomplete_frames_do_not_satisfy_queued_or_unrelated_requests():
    async def scenario():
        async with pair() as (bridge, host):
            picker = await started(bridge, host)
            first = asyncio.create_task(picker.read())
            await host.expect("1 frame")
            second = asyncio.create_task(picker.read())
            with pytest.raises(ValueError):
                await bridge.request(1, "frame")
            other = asyncio.create_task(bridge.request(bridge.new_id(), "ping"))
            await host.expect("2 ping")
            host.reply(2, b"", "ready")
            assert await other is None and not first.done() and not second.done()
            host.writer.write(f"1 ok {len(UPDATED)}\n".encode() + UPDATED[:-2])
            await host.writer.drain()
            assert not first.done() and not second.done()
            host.writer.write(UPDATED[-2:])
            assert base64.b64decode((await first)["data"]) == UPDATED
            await host.expect("1 frame")
            host.reply(1, LATEST)
            assert base64.b64decode((await second)["data"]) == LATEST
            await picker.close()
            await host.expect("1 close")

    asyncio.run(scenario())


def test_stopped_source_cannot_feed_the_next_sessions_frame():
    async def scenario():
        async with pair() as (bridge, host):
            old = await started(bridge, host)
            interrupted = asyncio.create_task(old.read())
            await host.expect("1 frame")
            await old.close()
            await host.expect("1 close")
            with pytest.raises(ValueError):
                await interrupted
            new = mac.Picker("display", bridge)
            assert await host.exchange(new.preview(), "2 display", UPDATED) == image(UPDATED)
            await host.exchange(new.start(), "2 start", b"", "ready")
            pending = asyncio.create_task(new.read())
            await host.expect("2 frame")
            host.reply(1, FRAME)
            host.reply(2, LATEST)
            assert base64.b64decode((await pending)["data"]) == LATEST
            assert not old.ready and new.ready
            await new.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["changed", "timeout", "unavailable"])
def test_revoked_stream_never_reopens_a_picker_from_a_read(status):
    async def scenario():
        async with pair() as (bridge, host):
            picker = await started(bridge, host)
            with pytest.raises(ValueError) as error:
                await host.exchange(picker.read(), "1 frame", b"", status)
            assert str(error.value) == mac.ERRORS[status]
            await host.expect("1 close")
            with pytest.raises(ValueError):
                await picker.read()
            assert bridge.sequence == 1 and not picker.ready
            await host.exchange(bridge.request(bridge.new_id(), "ping"), "2 ping", b"", "ready")

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "status",
    list(mac.ERRORS),
)
def test_failed_preview_needs_an_explicit_retry_and_preserves_reason(status):
    async def scenario():
        async with pair() as (bridge, host):
            picker = mac.Picker("display", bridge)
            with pytest.raises(ValueError) as err:
                await host.exchange(picker.preview(), "1 display", b"", status)
            assert str(err.value) == mac.ERRORS[status]
            await host.expect("1 close")
            assert not picker.ready and not bridge.pending
            with pytest.raises(ValueError):
                await picker.read()
            assert await host.exchange(picker.preview(), "2 display", UPDATED) == image(UPDATED)
            retry = asyncio.create_task(picker.preview())
            await host.expect("2 close")
            await host.expect("3 display")
            host.reply(3, LATEST)
            assert await retry == image(LATEST)
            await picker.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("during", ["preview", "start", "read", "cancel_task"])
def test_close_discards_any_inflight_image_even_after_retry(during):
    async def scenario():
        async with pair() as (bridge, host):
            picker = mac.Picker("display", bridge)
            if during != "preview":
                await host.exchange(picker.preview(), "1 display")
            if during in ("read", "cancel_task"):
                await host.exchange(picker.start(), "1 start", b"", "ready")
            action = {"preview": picker.preview, "start": picker.start}.get(during, picker.read)
            task = asyncio.create_task(action())
            await host.expect("1 " + {"preview": "display", "start": "start"}.get(during, "frame"))
            if during == "cancel_task":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                await picker.close()
                with pytest.raises(ValueError):
                    await task
            await host.expect("1 close")
            assert not picker.ready and not bridge.pending
            job = asyncio.create_task(picker.preview())
            await host.expect("2 display")
            host.reply(1, UPDATED)
            host.reply(2, LATEST)
            assert await job == image(LATEST)
            await picker.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "reply",
    [b"", b"1 ok 5\nabc", b"1 ok 8388609\n", b"0 ok 2\n", b"2 ready 0\n", b"1 denied 2\n", b"x" * 150],
)
def test_truncated_oversize_or_invalid_response_disconnects_the_bridge(reply):
    async def scenario():
        async with pair() as (bridge, host):
            picker = await started(bridge, host)
            job = asyncio.create_task(picker.read())
            await host.expect("1 frame")
            host.writer.write(reply)
            host.writer.close()
            with pytest.raises(ValueError) as err:
                await job
            assert str(err.value) == mac.DISCONNECTED
            assert not picker.ready and not bridge.connected and not bridge.pending
            with pytest.raises(ValueError):
                await picker.preview()

    asyncio.run(scenario())


@pytest.mark.parametrize("raw", [b"private marker", UPDATED[:-2]])
def test_invalid_image_revokes_the_picker_without_exposing_bytes(raw):
    async def scenario():
        async with pair() as (bridge, host):
            picker = await started(bridge, host)
            with pytest.raises(ValueError) as err:
                await host.exchange(picker.read(), "1 frame", raw)
            assert str(err.value) == mac.UNAVAILABLE
            await host.expect("1 close")
            assert not picker.ready
            with pytest.raises(ValueError):
                await picker.read()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "release", ["deselect", "switch", "owner_exit", "stop", "failed_publish", "unused", "expired"]
)
def test_owner_releases_picker_and_forgets_stale_id(release, tmp_path):
    async def scenario():
        async with pair() as (bridge, host):
            owner = desktop.Desktop(tmp_path / "workspace")
            owner.capture_bridge = bridge
            (option,) = await owner.command("screens", {"kind": "window"})
            assert option["picker"] and option["live"] and option["kind"] == "window"
            assert bridge.sequence == 0
            key = option["id"]
            choice = owner.screens[key]
            preview = await host.exchange(owner.command("screen_preview", {"id": key}), "1 window")
            assert preview["image"] == image(FRAME)
            assert choice.ready and (await owner.command("preview", {"screen": key}))["ttl"] == 300
            if release == "deselect":
                await owner.command("screen_preview", {"id": None})
            elif release == "switch":
                (new,) = await owner.command("screens", {"kind": "display"})
                assert new["picker"] and new["id"] != key
            elif release == "owner_exit":
                await owner.stop()
            elif release == "stop":
                # Publish only to the owner's in-memory model, with no listener or relay.
                owner.relay = "local"
                owner.local_url = "http://127.0.0.1:0"
                state = await host.exchange(owner.command("start", {"screen": key}), "1 start", b"", "ready")
                assert state["liveScreen"] and key not in str(state) and image(FRAME) not in str(state)
                share = owner.share
                landing = await share.read("root")
                capture = next(x["node"] for x in landing["links"] if x["label"].startswith("SCREEN NOW"))
                with pytest.raises(ValueError):
                    await share.read("screen")
                page = await host.exchange(share.read(capture), "1 frame", UPDATED)
                assert page["data"] == base64.b64encode(UPDATED).decode()
                await owner.command("stop", {})
            else:
                share = desktop.Share(owner.data, {}, [], None if release == "unused" else choice, 300)
                share.connect = AsyncMock(side_effect=OSError("Synthetic failure"))
                with pytest.raises(ValueError):
                    if release == "unused":
                        await owner._publish(share)
                    else:
                        status = "timeout" if release == "expired" else "ready"
                        await host.exchange(owner._publish(share), "1 start", b"", status)
                assert share.connect.await_count == (0 if release == "expired" else 1)
            await host.expect("1 close")
            assert not choice.ready and owner.selected_screen is None and key not in owner.screens
            with pytest.raises(ValueError):
                await owner.command("preview", {"screen": key})
            with pytest.raises(ValueError):
                await choice.read()

    asyncio.run(scenario())
