"""Fake Win32 paint target and a separate, entirely synthetic Xvfb server."""

import asyncio
import base64
import ctypes as ct
import os
import select
import shutil
import subprocess
import sys
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from PIL import Image

from pcp import desktop_window_other as module


def red_image(value):
    with Image.open(BytesIO(base64.b64decode(value))) as image:
        assert image.format == "JPEG"
        red, green, blue = image.convert("RGB").getextrema()
        assert red[0] > 235 and green[1] < 15 and blue[1] < 15


@pytest.fixture
def win32(monkeypatch):
    # No native Windows API is called, even on a Windows runner.
    monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))
    api = Mock()
    monkeypatch.setattr(ct, "WinDLL", lambda _: api, raising=False)
    monkeypatch.setattr(ct, "WINFUNCTYPE", ct.CFUNCTYPE, raising=False)
    state = SimpleNamespace(
        api=api, pid=os.getpid() + 12345, created=123, title="Fjord window", protected=False
    )
    api.EnumWindows.side_effect = lambda callback, context: [
        callback(hwnd, context) for hwnd in (10, 11, 12, 13)
    ]
    api.GetShellWindow.return_value = 12
    api.GetDesktopWindow.return_value = 99
    api.GetAncestor.side_effect = lambda hwnd, _: hwnd
    api.IsWindowVisible.return_value = 1
    api.IsIconic.return_value = 0
    api.IsHungAppWindow.return_value = 0
    api.DwmGetWindowAttribute.return_value = 0

    def ownership(handle, pid):
        ct.cast(pid, ct.POINTER(module.U32))[0] = os.getpid() if handle == 13 else state.pid
        return 42

    api.GetWindowThreadProcessId.side_effect = ownership

    def string(buffer, text):
        buffer.value = text
        return len(text)

    api.GetWindowTextW.side_effect = lambda hwnd, out, _: string(
        out, "PCP Desktop" if hwnd == 11 else state.title
    )
    api.GetClassNameW.side_effect = lambda hwnd, out, _: string(out, "DemoWindow")

    def protect(handle, ptr):
        ct.cast(ptr, ct.POINTER(module.U32))[0] = int(state.protected)
        return 1

    api.GetWindowDisplayAffinity.side_effect = protect
    api.OpenProcess.return_value = 101

    def times(process, started, *args):
        ct.cast(started, ct.POINTER(ct.c_uint64))[0] = state.created
        return 1

    api.GetProcessTimes.side_effect = times

    def bounds(handle, rect):
        rect[:] = (-128, -64, -96, -48)
        return 1

    api.GetWindowRect.side_effect = bounds
    api.CreateCompatibleDC.return_value = 201
    api.SelectObject.return_value = 301
    storage = ct.create_string_buffer(32 * 16 * 4)

    def allocate(dc, header, usage, bits, *_):
        ct.cast(bits, ct.POINTER(ct.c_void_p))[0] = ct.addressof(storage)
        return 401

    api.CreateDIBSection.side_effect = allocate

    def paint(handle, dc, flags):
        assert (handle, dc, flags) == (10, 201, 2)
        storage.raw = b"\x00\x00\xff\xff" * (32 * 16)
        return 1

    api.PrintWindow.side_effect = paint
    api.GdiFlush.return_value = 1
    return state


def test_window_picker_excludes_freebotter_and_legacy_title(win32):
    win32.title = "Freebotter"
    assert not module.windows()


def test_printwindow_requires_preview_and_releases_native_handles(win32):
    async def scenario():
        (window,) = module.windows()
        assert window.live and "Fjord window" in window.label
        with pytest.raises(ValueError):
            await window.read()
        api = win32.api
        api.PrintWindow.assert_not_called()
        preview = await window.preview()
        assert preview.startswith("data:image/jpeg;base64,")
        red_image(preview.split(",")[1])
        answer = await window.read()
        assert answer["mime"] == "image/jpeg"
        red_image(answer["data"])
        assert api.PrintWindow.call_args_list == [call(10, 201, 2)] * 2
        assert api.DeleteObject.call_args_list == [call(401)] * 2
        assert api.DeleteDC.call_args_list == [call(201)] * 2
        assert api.OpenProcess.call_count == api.CloseHandle.call_count
        api.GetDC.assert_not_called()
        api.BitBlt.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "reason", ["pid", "restarted", "title", "minimized", "protected", "blocked", "blank", "during"]
)
def test_printwindow_aborts_on_changed_or_unavailable_target(win32, reason):
    async def scenario():
        (window,) = module.windows()
        await window.preview()
        api = win32.api
        if reason == "pid":
            win32.pid += 1
        elif reason == "restarted":
            win32.created += 1
        elif reason == "title":
            win32.title = "Changed"
        elif reason == "minimized":
            api.IsIconic.return_value = 1
        elif reason == "protected":
            win32.protected = True
        elif reason in ("blocked", "blank"):
            api.PrintWindow.side_effect = None
            api.PrintWindow.return_value = int(reason == "blank")
        elif reason == "during":
            paint = api.PrintWindow.side_effect

            def swap(*args):
                win32.pid += 1
                return paint(*args)

            api.PrintWindow.side_effect = swap
        with pytest.raises(ValueError):
            await window.read()
        attempts = 2 if reason in ("blocked", "blank", "during") else 1
        assert (
            api.PrintWindow.call_count == api.DeleteDC.call_count == api.DeleteObject.call_count == attempts
        )
        with pytest.raises(ValueError):
            await window.read()
        assert api.PrintWindow.call_count == attempts

    asyncio.run(scenario())


def test_no_x11_fallback_on_wayland_or_forwarded_displays(monkeypatch):
    monkeypatch.setattr(module, "sys", SimpleNamespace(platform="linux"))
    native = Mock(side_effect=AssertionError("Must not open a display"))
    monkeypatch.setattr(module, "_X11", native)
    monkeypatch.setenv("DISPLAY", ":901")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    with pytest.raises(ValueError):
        module.windows()
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("DISPLAY", "remote.example:0")
    with pytest.raises(ValueError):
        module.windows()
    native.assert_not_called()


# Run as a separate X client so XRes can identify the window owner independently.
_SYNTHETIC_CLIENT = """
from ctypes import CDLL,c_char_p,c_void_p as P,c_ulong as U,c_int as I
x=CDLL("libX11.so.6")
def f(name, result, *args):
    fn=getattr(x,name)
    fn.restype=result
    fn.argtypes=args
    return fn
display=f("XOpenDisplay",P,c_char_p)(None)
assert display
root=f("XDefaultRootWindow",U,P)(display)
def show(label,colour):
    handle=f("XCreateSimpleWindow",U,P,U,I,I,I,I,I,U,U)(display,root,0,0,80,40,0,0,colour)
    f("XStoreName",I,P,U,c_char_p)(display,handle,label)
    f("XMapWindow",I,P,U)(display,handle)
    f("XSync",I,P,I)(display,0)
    return handle
show(b"PCP Desktop",0x0000ff)
chosen=show(b"Red",0xff0000)
print("ready",flush=True)
input()
show(b"Cover",0x00ff00)
print("covered",flush=True)
input()
f("XDestroyWindow",I,P,U)(display,chosen)
f("XSync",I,P,I)(display,0)
print("closed",flush=True)
input()
"""


def line(process):
    assert select.select([process.stdout], [], [], 5)[0]
    return process.stdout.readline().strip()


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("Xvfb"), reason="needs a private Xvfb server")
@pytest.mark.parametrize("composite", [True, False])
def test_x11_composite_reads_only_approved_window_even_if_covered(monkeypatch, tmp_path, composite):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XAUTHORITY", str(tmp_path / "unused"))
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    server = subprocess.Popen(
        [
            "Xvfb",
            "-displayfd",
            "1",
            "-screen",
            "0",
            "320x240x24",
            "-nolisten",
            "tcp",
            "+extension" if composite else "-extension",
            "Composite",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        display = line(server)
        assert display.isdigit() and server.poll() is None
        monkeypatch.setenv("DISPLAY", ":" + display)
        if not composite:
            with pytest.raises(ValueError, match="XComposite"):
                module.windows()
            return
        app = subprocess.Popen(
            [sys.executable, "-c", _SYNTHETIC_CLIENT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert line(app) == "ready"
            (window,) = module.windows()
            assert "Red" in window.label and window._identity.pid == app.pid
            red_image(asyncio.run(window.preview()).split(",")[1])
            app.stdin.write("cover\n")
            app.stdin.flush()
            assert line(app) == "covered"
            assert len(module.windows()) == 2
            red_image(asyncio.run(window.read())["data"])
            app.stdin.write("close\n")
            app.stdin.flush()
            assert line(app) == "closed"
            with pytest.raises(ValueError):
                asyncio.run(window.read())
        finally:
            app.terminate()
            app.wait(timeout=3)
    finally:
        server.terminate()
        server.wait(timeout=3)
