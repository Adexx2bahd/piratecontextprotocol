"""Desktop capture is only initialized after an explicit local selection."""

from __future__ import annotations

import asyncio
import base64
import os
import platform
import secrets
import sys
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PIL import Image

from pcp.desktop_window_mac import Picker

UNAVAILABLE = "Display unavailable. Check the display connection and choose it again."
LEGACY_DENIED = (
    "macOS denied Screen Recording. If Freebotter is already enabled, quit the app completely "
    "and open the installed copy from Applications."
)


def _system_picker():
    if sys.platform != "darwin":
        return False
    major = platform.mac_ver()[0].partition(".")[0]
    # An unknown OS version must never fall back to requesting broad screen access.
    return major not in {"12", "13"}


async def close_sources(sources):
    """Revoke picker sessions before dropping local choices. Repeated cleanup is harmless."""
    for source in tuple(sources):
        close = getattr(source, "close", None)
        if close is not None:
            await close()


def _jpeg(image: Image.Image) -> str:
    image = image.convert("RGB")
    image.thumbnail((1800, 1200), Image.Resampling.LANCZOS)
    output = BytesIO()
    image.save(output, "JPEG", quality=84)
    return base64.b64encode(output.getvalue()).decode("ascii")


def _mac_displays():
    # mss on macOS reports geometry alone. Also bind the display IDs used by CoreGraphics.
    from ctypes import CDLL, POINTER, byref, c_int32, c_uint32

    cg = CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    active = cg.CGGetActiveDisplayList
    active.argtypes = [c_uint32, POINTER(c_uint32), POINTER(c_uint32)]
    active.restype = c_int32
    ids = (c_uint32 * 32)()
    count = c_uint32()
    if active(len(ids), ids, byref(count)) != 0:
        raise ValueError(UNAVAILABLE)
    return tuple(ids[: count.value])


def _layout(device):
    layout = tuple(
        tuple(m.get(field) for field in ("left", "top", "width", "height", "unique_id", "name"))
        for m in device.monitors[1:]
    )
    if sys.platform == "darwin":
        return tuple((*geometry, number) for geometry, number in zip(layout, _mac_displays(), strict=True))
    return layout


def _permissions(*, ask=False):
    if sys.platform == "darwin":
        if _system_picker():
            # Never fall back to the legacy display API if the picker is cancelled or fails.
            raise ValueError(UNAVAILABLE)
        from ctypes import CDLL, c_bool

        cg = CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGPreflightScreenCaptureAccess.restype = c_bool
        cg.CGRequestScreenCaptureAccess.restype = c_bool
        if not cg.CGPreflightScreenCaptureAccess() and not (ask and cg.CGRequestScreenCaptureAccess()):
            raise ValueError(LEGACY_DENIED)


def _displays():
    import mss

    try:
        _permissions(ask=True)
        with mss.MSS() as device:
            layout = _layout(device)
        if not layout:
            raise ValueError
        return layout
    except ValueError as exc:
        raise ValueError(LEGACY_DENIED if str(exc) == LEGACY_DENIED else UNAVAILABLE) from None
    except Exception:
        raise ValueError(UNAVAILABLE) from None


def _capture(layout, index):
    import mss

    try:
        _permissions()
        with mss.MSS() as device:
            if _layout(device) != layout:
                raise ValueError
            shot = device.grab(device.monitors[index + 1])
            if sys.platform == "darwin" and _layout(device) != layout:
                raise ValueError(UNAVAILABLE)
            return _jpeg(Image.frombytes("RGB", shot.size, shot.rgb))
    except Exception:
        raise ValueError(UNAVAILABLE) from None


async def _portal():
    """Wayland users choose one still in the system dialog. Remote reads cannot reopen it."""
    from dbus_next import Message, MessageType, Variant
    from dbus_next.aio import MessageBus

    bus = await MessageBus().connect()
    target = "org.freedesktop.portal.Desktop"
    token = "pcp" + secrets.token_hex(12)
    path = "/org/freedesktop/portal/desktop/request/" + bus.unique_name[1:].replace(".", "_") + "/" + token
    reply = asyncio.get_running_loop().create_future()

    def response(msg):
        if (
            msg.message_type == MessageType.SIGNAL
            and msg.path == path
            and msg.member == "Response"
            and msg.interface == "org.freedesktop.portal.Request"
            and not reply.done()
        ):
            reply.set_result(msg.body)

    try:
        bus.add_message_handler(response)
        await bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=[f"type='signal',sender='{target}',path='{path}',member='Response'"],
            )
        )
        result = await bus.call(
            Message(
                destination=target,
                path="/org/freedesktop/portal/desktop",
                interface="org.freedesktop.portal.Screenshot",
                member="Screenshot",
                signature="sa{sv}",
                body=["", {"interactive": Variant("b", True), "handle_token": Variant("s", token)}],
            )
        )
        if result.message_type == MessageType.ERROR or result.body != [path]:
            raise ValueError
        code, options = await reply
        if code != 0:
            raise ValueError
        uri = urlsplit(options["uri"].value)
        if uri.scheme != "file" or uri.netloc or not uri.path.startswith("/"):
            raise ValueError
        with Image.open(Path(unquote(uri.path)), formats=["PNG", "JPEG"]) as image:
            if image.width * image.height > 50_000_000:
                raise ValueError
            return _jpeg(image)
    finally:
        bus.disconnect()


@dataclass
class Screen:
    label: str
    layout: tuple
    index: int
    frame: str = ""

    @property
    def live(self):
        return bool(self.layout)

    async def preview(self):
        if self.live:
            self.frame = await asyncio.to_thread(_capture, self.layout, self.index)
        else:
            try:
                self.frame = await asyncio.wait_for(_portal(), 45)
            except Exception:
                raise ValueError("No image selected. Confirm your choice in the system dialog.") from None
        return "data:image/jpeg;base64," + self.frame

    async def read(self):
        if not self.frame:
            raise ValueError(UNAVAILABLE)
        if self.live:
            self.frame = await asyncio.to_thread(_capture, self.layout, self.index)
        return {"mime": "image/jpeg", "data": self.frame}


async def screens():
    if _system_picker():
        return [Picker("display")]
    if sys.platform == "linux" and (
        os.getenv("XDG_SESSION_TYPE") == "wayland" or os.getenv("WAYLAND_DISPLAY")
    ):
        return [Screen("Still image from system picker", (), 0)]
    layout = await asyncio.to_thread(_displays)
    return [Screen(f"Display {i + 1} · {m[2]} × {m[3]}", layout, i) for i, m in enumerate(layout)]


async def windows():
    """Only invoked by the owner's window picker. No cropping a full display."""
    if sys.platform == "linux" and (
        os.getenv("XDG_SESSION_TYPE") == "wayland" or os.getenv("WAYLAND_DISPLAY")
    ):
        return [Screen("Choose a window in the system screenshot dialog (still image)", (), 0)]
    if sys.platform == "darwin":
        if _system_picker():
            return [Picker("window")]
        raise ValueError("Single-window sharing on Mac requires macOS 14 or later.")
    from pcp.desktop_window_other import windows as available

    choices = await asyncio.to_thread(available)
    if not choices:
        raise ValueError(
            "No accessible windows found. Open a visible window and check screen recording permissions. Single-window sharing on Mac requires macOS 14 or later."
        )
    return choices
