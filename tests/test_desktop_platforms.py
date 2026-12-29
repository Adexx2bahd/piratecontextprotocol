"""Cross-platform Desktop screen tests. All capture, permission and portal APIs are fakes."""

import asyncio
import base64
import ctypes
import json
import sys
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from pcp import desktop
from pcp import desktop_screen as screen


@pytest.fixture
def device(monkeypatch):
    # Override the module's platform, never the running interpreter's event-loop policy.
    monkeypatch.setattr(screen, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monitors = [
        dict(left=-8, top=0, width=24, height=10),  # mss aggregate, never a choice
        dict(left=-8, top=0, width=8, height=6, name="A", unique_id="first"),
        dict(left=0, top=0, width=16, height=10, name="B", unique_id="second"),
    ]
    grab = Mock(return_value=SimpleNamespace(size=(16, 10), rgb=b"\x00\x22\xff" * 160))
    fake = SimpleNamespace(monitors=monitors, grab=grab)
    fake.open = Mock(return_value=nullcontext(fake))
    monkeypatch.setitem(sys.modules, "mss", SimpleNamespace(MSS=fake.open))
    return fake


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_each_live_read_captures_only_the_previewed_monitor(device, platform, monkeypatch):
    screen.sys.platform = platform
    if platform == "darwin":
        monkeypatch.setattr(screen, "platform", SimpleNamespace(mac_ver=lambda: ("13.6",)))
        monkeypatch.setattr(screen, "_permissions", lambda **kwargs: None)
        monkeypatch.setattr(screen, "_mac_displays", lambda: (11, 22))

    async def scenario():
        choices = await screen.screens()
        assert len(choices) == 2 and all(choice.live for choice in choices)
        assert [choice.index for choice in choices] == [0, 1]
        assert "8 × 6" in choices[0].label and "16 × 10" in choices[1].label
        selected = choices[1]
        with pytest.raises(ValueError):
            await selected.read()
        device.grab.assert_not_called()
        preview = await selected.preview()
        device.grab.assert_called_once_with(device.monitors[2])
        device.grab.return_value = SimpleNamespace(size=(16, 10), rgb=b"\xff\x10\x22" * 160)
        result = await selected.read()
        assert result["mime"] == "image/jpeg" and preview != "data:image/jpeg;base64," + result["data"]
        with Image.open(BytesIO(base64.b64decode(result["data"]))) as output:
            assert output.format == "JPEG" and output.size == (16, 10)
        device.grab.return_value = SimpleNamespace(size=(16, 10), rgb=b"\x00\xff\x12" * 160)
        latest = await selected.read()
        assert len({preview.split(",", 1)[1], result["data"], latest["data"]}) == 3
        assert device.grab.call_count == 3
        assert all(grab.args == (device.monitors[2],) for grab in device.grab.call_args_list)

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["moved", "replaced", "reordered", "disconnected", "capture_error"])
def test_monitor_changes_and_read_failure_never_fall_back_to_another_display(device, change):
    async def scenario():
        selected = (await screen.screens())[1]
        await selected.preview()
        if change == "moved":
            device.monitors[2]["top"] = 17
        elif change == "replaced":
            device.monitors[2]["unique_id"] = "new"
        elif change == "reordered":
            device.monitors[1:] = reversed(device.monitors[1:])
        elif change == "disconnected":
            device.monitors.pop()
        else:
            device.grab.side_effect = OSError("Synthetic capture error")
        with pytest.raises(ValueError) as error:
            await selected.read()
        assert str(error.value) == screen.UNAVAILABLE
        assert device.grab.call_count == (2 if change == "capture_error" else 1)

    asyncio.run(scenario())


def test_platform_without_a_physical_display_fails_closed(device):
    del device.monitors[1:]
    with pytest.raises(ValueError):
        asyncio.run(screen.screens())
    device.grab.assert_not_called()


@pytest.mark.parametrize("granted", [True, False])
def test_legacy_macos_only_local_discovery_can_request_recording_permission(monkeypatch, device, granted):
    screen.sys.platform = "darwin"
    monkeypatch.setattr(screen, "platform", SimpleNamespace(mac_ver=lambda: ("13.6",)))
    preflight = Mock(return_value=False)
    request = Mock(return_value=granted)
    framework = SimpleNamespace(
        CGPreflightScreenCaptureAccess=preflight, CGRequestScreenCaptureAccess=request
    )
    monkeypatch.setattr(ctypes, "CDLL", Mock(return_value=framework))
    monkeypatch.setattr(screen, "_mac_displays", lambda: (11, 22))

    async def scenario():
        if not granted:
            with pytest.raises(ValueError):
                await screen.screens()
            device.open.assert_not_called()
            device.grab.assert_not_called()
        else:
            monitor = (await screen.screens())[1]
            preflight.return_value = True
            await monitor.preview()
            device.grab.assert_called_once_with(device.monitors[2])
            preflight.return_value = False
            with pytest.raises(ValueError):
                await monitor.read()
            device.grab.assert_called_once()
        request.assert_called_once_with()

    asyncio.run(scenario())


@pytest.mark.parametrize("when", ["before", "during", "layout_mismatch", "cg_error"])
def test_macos_rejects_replaced_monitor_with_identical_geometry(monkeypatch, device, when):
    screen.sys.platform = "darwin"
    monkeypatch.setattr(screen, "platform", SimpleNamespace(mac_ver=lambda: ("13.6",)))
    monkeypatch.setattr(screen, "_permissions", lambda **kwargs: None)
    displays = [11, 22]

    def active(limit, ids, count):
        assert limit >= len(displays)
        ids[: len(displays)] = displays
        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32))[0] = len(displays)
        return 0

    query = Mock(side_effect=active)
    monkeypatch.setattr(ctypes, "CDLL", Mock(return_value=SimpleNamespace(CGGetActiveDisplayList=query)))
    for info in device.monitors[1:]:
        info.pop("name")
        info.pop("unique_id")

    async def scenario():
        monitor = (await screen.screens())[1]
        await monitor.preview()
        if when == "before":
            displays[1] = 33
        elif when == "during":

            def swap(_monitor):
                displays[1] = 33
                return device.grab.return_value

            device.grab.side_effect = swap
        elif when == "layout_mismatch":
            displays.pop()
        else:
            query.side_effect = lambda *_: 1
        with pytest.raises(ValueError):
            await monitor.read()
        assert device.grab.call_count == (2 if when == "during" else 1)

    asyncio.run(scenario())


@pytest.mark.parametrize("version", ["14.0", "15.2", "27.2", "10.16", ""])
def test_macos_picker_discovery_has_no_capture_or_permission_side_effects(device, monkeypatch, version):
    screen.sys.platform = "darwin"
    monkeypatch.setattr(screen, "platform", SimpleNamespace(mac_ver=lambda: (version,)))
    library = Mock(side_effect=AssertionError("legacy permissions must not be queried"))
    monkeypatch.setattr(ctypes, "CDLL", library)
    spawn = AsyncMock(side_effect=AssertionError("only a local preview can open the system picker"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    async def scenario():
        (display,) = await screen.screens()
        (window,) = await screen.windows()
        assert display.kind == "display" and window.kind == "window"
        for item in (display, window):
            assert item.live and item.picker
            with pytest.raises(ValueError):
                await item.read()
        await screen.close_sources([display, window])
        device.open.assert_not_called()
        device.grab.assert_not_called()
        library.assert_not_called()
        spawn.assert_not_awaited()

    asyncio.run(scenario())


@pytest.fixture
def portal(monkeypatch, device):
    # Present the same small D-Bus interface on Windows and macOS, where dbus-next isn't installed.
    device.open.side_effect = AssertionError("Wayland must not access the X11 backend")
    kind = SimpleNamespace(SIGNAL="signal", ERROR="error")
    bus = SimpleNamespace(unique_name=":1.12", disconnect=Mock(), mode="success", calls=[])
    bus.connect = AsyncMock(return_value=bus)
    bus.add_message_handler = lambda callback: setattr(bus, "handle", callback)

    async def call(message):
        bus.calls.append(message.member)
        if message.member == "AddMatch":
            bus.match = message.body[0]
            return SimpleNamespace(message_type="ok", body=[])
        assert message.member == "Screenshot"
        assert message.interface == "org.freedesktop.portal.Screenshot"
        options = message.body[1]
        assert options["interactive"].value is True
        path = "/org/freedesktop/portal/desktop/request/1_12/" + options["handle_token"].value
        assert path in bus.match
        uri = {
            "web": "https://invalid.example/example.png",
            "host": "file://other/example.png",
            "relative": "file:example.png",
        }.get(bus.mode, "file:///synthetic%20screen.png")
        signal = dict(message_type=kind.SIGNAL, member="Response", interface="org.freedesktop.portal.Request")
        # A different chooser's result must not satisfy this request.
        bus.handle(SimpleNamespace(**signal, path=path + "_other", body=[1, {}]))
        body = [1, {}] if bus.mode == "cancel" else [0, {"uri": SimpleNamespace(value=uri)}]
        bus.handle(SimpleNamespace(**signal, path=path, body=body))
        return SimpleNamespace(message_type="ok", body=[path if bus.mode != "wrong_path" else "/other"])

    bus.call = call
    module = SimpleNamespace(
        Message=SimpleNamespace,
        MessageType=kind,
        Variant=lambda signature, value: SimpleNamespace(value=value),
    )
    monkeypatch.setitem(sys.modules, "dbus_next", module)
    monkeypatch.setitem(sys.modules, "dbus_next.aio", SimpleNamespace(MessageBus=lambda: bus))
    bus.open_image = Mock(return_value=Image.new("RGB", (8, 8), "blue"))
    monkeypatch.setattr(screen.Image, "open", bus.open_image)
    return bus


@pytest.mark.parametrize(
    "variable,value", [("WAYLAND_DISPLAY", "wayland-0"), ("XDG_SESSION_TYPE", "wayland")]
)
def test_wayland_static_image_never_reopens_portal(portal, monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)

    async def scenario():
        (still,) = await screen.screens()
        assert not still.live and not portal.calls
        with pytest.raises(ValueError):
            await still.read()
        assert not portal.calls
        preview = await still.preview()
        first = await still.read()
        assert first == await still.read()
        assert preview == "data:image/jpeg;base64," + first["data"]
        assert portal.calls == ["AddMatch", "Screenshot"]
        portal.open_image.assert_called_once()
        assert portal.open_image.call_args.args[0].name == "synthetic screen.png"
        portal.disconnect.assert_called_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["cancel", "web", "host", "relative", "wrong_path"])
def test_wayland_invalid_choice_never_reads_an_image(portal, monkeypatch, failure):
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    portal.mode = failure

    async def scenario():
        (still,) = await screen.screens()
        with pytest.raises(ValueError):
            await still.preview()
        with pytest.raises(ValueError):
            await still.read()
        portal.open_image.assert_not_called()
        portal.disconnect.assert_called_once()

    asyncio.run(scenario())


def test_relay_cannot_enable_or_direct_screen_capture():
    async def scenario():
        ws = SimpleNamespace(recv=AsyncMock(), send=AsyncMock())
        session = desktop.Share(None, {"1": "synthetic"}, [], None, 300)
        session.ws = ws
        await session.read("root")
        request = {"t": "read", "node": "screen", "id": "one"}
        ws.recv.return_value = json.dumps(request)
        await session.answer()
        assert json.loads(ws.send.call_args.args[0]) == {"id": "one", "error": "unavailable"}
        for extra in [
            {"t": "screen_preview"},
            {"node": "../screen"},
            {"screen": "all"},
            {"url": "file:///sample"},
        ]:
            ws.recv.return_value = json.dumps(request | extra)
            with pytest.raises(ValueError):
                await session.answer()
        ws.send.assert_awaited_once()

    asyncio.run(scenario())
