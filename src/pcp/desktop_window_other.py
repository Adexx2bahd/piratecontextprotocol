"""One explicitly selected native window. No framebuffer, desktop DC or region capture."""

from __future__ import annotations

import asyncio
import ctypes as ct
import os
import re
import struct
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from PIL import Image

UNAVAILABLE = "Window unavailable or changed. Choose it again and preview the image."
X_REQUIRED = "Window sharing requires a local X11 display with XComposite and XRes 1.2."
COMPOSITE = "Cannot obtain a private XComposite window image. Enable compositing and try again."
PRINT_FAILED = "This application cannot provide a window image through PrintWindow."
MAX_PIXELS = 32_000_000
PTR, U32, I32, U16, U8 = ct.c_void_p, ct.c_uint32, ct.c_int32, ct.c_uint16, ct.c_uint8


def _function(library, name, result, *parameters):
    fn = getattr(library, name)
    fn.restype = result
    fn.argtypes = parameters
    return fn


def _dimensions(width, height):
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
        raise ValueError(UNAVAILABLE)


@dataclass(frozen=True)
class _Identity:
    handle: int
    pid: int
    started: int
    title: str
    kind: str

    def __post_init__(self):
        if (
            not self.handle
            or self.pid <= 0
            or self.pid in (os.getpid(), os.getppid())
            or not self.started
            or not self.title.strip()
            or not self.title.isprintable()
            or "pcp desktop" in self.title.casefold().replace("-", " ")
            or "pcp desktop" in self.kind.casefold().replace("-", " ")
            or "freebotter" in self.title.casefold()
            or "freebotter" in self.kind.casefold()
        ):
            raise ValueError(UNAVAILABLE)


@dataclass(slots=True)
class Window:
    label: str
    _identity: _Identity = field(repr=False)
    _backend: object = field(repr=False)
    _approved: bool = field(default=False, init=False)
    live: ClassVar[bool] = True

    def _frame(self):
        from pcp.desktop_screen import _jpeg

        try:
            target = self._identity
            with self._backend() as device:
                if device.identity(target.handle) != target:
                    raise ValueError(UNAVAILABLE)
                image = device.image(target.handle)
                if device.identity(target.handle) != target:
                    raise ValueError(UNAVAILABLE)
            return _jpeg(image)
        except (OSError, AttributeError, struct.error, OverflowError):
            raise ValueError(UNAVAILABLE) from None

    async def preview(self) -> str:
        self._approved = False
        value = await asyncio.to_thread(self._frame)
        self._approved = True
        return "data:image/jpeg;base64," + value

    async def read(self) -> dict[str, str]:
        if not self._approved:
            raise ValueError(UNAVAILABLE)
        try:
            return {"mime": "image/jpeg", "data": await asyncio.to_thread(self._frame)}
        except ValueError:
            self._approved = False
            raise


class _Win:
    """Bind the owner PID and process creation time to a visible top-level HWND."""

    def __init__(self):
        user = ct.WinDLL("user32")
        kernel = ct.WinDLL("kernel32")
        gdi = ct.WinDLL("gdi32")
        self.callback = ct.WINFUNCTYPE(I32, PTR, ct.c_ssize_t)
        self.enumerate = _function(user, "EnumWindows", I32, self.callback, ct.c_ssize_t)
        self.visible = _function(user, "IsWindowVisible", I32, PTR)
        self.iconic = _function(user, "IsIconic", I32, PTR)
        self.hung = _function(user, "IsHungAppWindow", I32, PTR)
        self.ancestor = _function(user, "GetAncestor", PTR, PTR, U32)
        self.shell = _function(user, "GetShellWindow", PTR)
        self.desktop = _function(user, "GetDesktopWindow", PTR)
        self.owner = _function(user, "GetWindowThreadProcessId", U32, PTR, PTR)
        self.title = _function(user, "GetWindowTextW", I32, PTR, PTR, I32)
        self.kind = _function(user, "GetClassNameW", I32, PTR, PTR, I32)
        self.bounds = _function(user, "GetWindowRect", I32, PTR, PTR)
        self.affinity = _function(user, "GetWindowDisplayAffinity", I32, PTR, PTR)
        self.cloaked = _function(ct.WinDLL("dwmapi"), "DwmGetWindowAttribute", I32, PTR, U32, PTR, U32)
        self.open_process = _function(kernel, "OpenProcess", PTR, U32, I32, U32)
        self.times = _function(kernel, "GetProcessTimes", I32, PTR, PTR, PTR, PTR, PTR)
        self.close = _function(kernel, "CloseHandle", I32, PTR)
        self.new_dc = _function(gdi, "CreateCompatibleDC", PTR, PTR)
        self.new_dib = _function(gdi, "CreateDIBSection", PTR, PTR, PTR, U32, PTR, PTR, U32)
        self.select = _function(gdi, "SelectObject", PTR, PTR, PTR)
        self.print_window = _function(user, "PrintWindow", I32, PTR, PTR, U32)
        self.flush = _function(gdi, "GdiFlush", I32)
        self.free_dc = _function(gdi, "DeleteDC", I32, PTR)
        self.free_dib = _function(gdi, "DeleteObject", I32, PTR)

    def candidates(self):
        handles = []

        def collect(handle, _):
            handles.append(handle)
            return len(handles) < 1024

        self.enumerate(self.callback(collect), 0)
        return handles

    def identity(self, handle):
        pid = U32()
        affinity, cloaked = U32(), U32()
        if (
            not self.owner(handle, ct.byref(pid))
            or pid.value in (0, os.getpid(), os.getppid())
            or handle in (self.shell(), self.desktop())
            or self.ancestor(handle, 2) != handle
            or not self.visible(handle)
            or self.iconic(handle)
            or self.hung(handle)
            or (self.affinity(handle, ct.byref(affinity)) and affinity.value)
            or self.cloaked(handle, 14, ct.byref(cloaked), 4) != 0
            or cloaked.value
        ):
            raise ValueError(UNAVAILABLE)
        title, kind = ct.create_unicode_buffer(1024), ct.create_unicode_buffer(256)
        if (
            not 0 < self.title(handle, title, len(title)) < len(title) - 1
            or not self.kind(handle, kind, len(kind))
            or kind.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")
        ):
            raise ValueError(UNAVAILABLE)
        process = self.open_process(0x1000, 0, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            raise ValueError(UNAVAILABLE)
        try:
            times = [ct.c_uint64() for _ in range(4)]
            if not self.times(process, *(ct.byref(v) for v in times)):
                raise ValueError(UNAVAILABLE)
            return _Identity(handle, pid.value, times[0].value, title.value, kind.value)
        finally:
            self.close(process)

    def image(self, handle):
        rect = (I32 * 4)()
        if not self.bounds(handle, rect):
            raise ValueError(UNAVAILABLE)
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        _dimensions(width, height)
        # A top-down 32-bit BI_RGB DIB, zero-filled before the target paints into it.
        header = ct.create_string_buffer(
            struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        )
        dc = self.new_dc(None)
        if not dc:
            raise ValueError(PRINT_FAILED)
        dib = None
        try:
            bits = PTR()
            dib = self.new_dib(dc, header, 0, ct.byref(bits), None, 0)
            if not dib or not bits.value:
                raise ValueError(PRINT_FAILED)
            size = width * height * 4
            ct.memset(bits, 0, size)
            prev = self.select(dc, dib)
            if not prev or prev == PTR(-1).value:
                raise ValueError(PRINT_FAILED)
            try:
                if not self.print_window(handle, dc, 2) or not self.flush():  # PW_RENDERFULLCONTENT
                    raise ValueError(PRINT_FAILED)
                image = Image.frombytes("RGB", (width, height), ct.string_at(bits, size), "raw", "BGRX")
                if not image.getbbox():
                    raise ValueError(PRINT_FAILED)
                return image
            finally:
                self.select(dc, prev)
        finally:
            self.free_dc(dc)
            if dib:
                self.free_dib(dib)


@contextmanager
def _windows():
    yield _Win()


class _Iterator(ct.Structure):
    _fields_ = [("data", PTR), ("remaining", I32), ("index", I32)]


class _Cookie(ct.Structure):
    _fields_ = [("sequence", U32)]


class _X11:
    """Checked XCB requests keep closed-window errors local to this connection."""

    def __init__(self):
        self.x = ct.CDLL("libxcb.so.1")
        self.composite = ct.CDLL("libxcb-composite.so.0")
        self.res = ct.CDLL("libxcb-res.so.0")
        self.free = _function(ct.CDLL(None), "free", None, PTR)
        self.atoms = {}

    def open(self, display):
        number = I32()
        self.c = _function(self.x, "xcb_connect", PTR, ct.c_char_p, PTR)(display.encode(), ct.byref(number))
        if not self.c or _function(self.x, "xcb_connection_has_error", I32, PTR)(self.c):
            raise ValueError(X_REQUIRED)
        setup = _function(self.x, "xcb_get_setup", PTR, PTR)(self.c)
        roots = _function(self.x, "xcb_setup_roots_iterator", _Iterator, PTR)(setup)
        if not 0 <= number.value < roots.remaining or U8.from_address(setup + 30).value != 0:
            raise ValueError(X_REQUIRED)
        for _ in range(number.value):
            _function(self.x, "xcb_screen_next", None, PTR)(ct.byref(roots))
        self.root = U32.from_address(roots.data).value
        comp = self.reply("composite_query_version", (U32, U32), 0, 4)
        res = self.reply("res_query_version", (U8, U8), 1, 2)
        if struct.unpack_from("=II", comp, 8) < (0, 2) or struct.unpack_from("=HH", res, 8) < (1, 2):
            raise ValueError(X_REQUIRED)

    def reply(self, name, types, *args, limit=65536):
        lib = (
            self.composite
            if name.startswith("composite_")
            else self.res
            if name.startswith("res_")
            else self.x
        )
        request = _function(lib, "xcb_" + name, _Cookie, PTR, *types)
        reply = _function(lib, "xcb_" + name + "_reply", PTR, PTR, _Cookie, PTR)
        result = reply(self.c, request(self.c, *args), None)
        if not result:
            raise ValueError(UNAVAILABLE)
        try:
            # X replies have a 32-byte header. Length counts additional four-byte words.
            size = U32.from_address(result + 4).value * 4
            if size > limit:
                raise ValueError(UNAVAILABLE)
            return ct.string_at(result, 32 + size)
        finally:
            self.free(result)

    def atom(self, name):
        if name not in self.atoms:
            data = self.reply("intern_atom", (U8, U16, ct.c_char_p), 1, len(name), name.encode())
            self.atoms[name] = struct.unpack_from("=I", data, 8)[0]
        return self.atoms[name]

    def prop(self, key, name, bits):
        atom = self.atom(name)
        if not atom:
            return b""
        data = self.reply("get_property", (U8, U32, U32, U32, U32, U32), 0, key, atom, 0, 0, 1024)
        if data[1] != bits:
            return b""
        after, length = struct.unpack_from("=II", data, 12)
        if after:
            raise ValueError(UNAVAILABLE)
        return data[32 : 32 + length * (bits // 8)]

    def candidates(self):
        for name in ("_NET_CLIENT_LIST_STACKING", "_NET_CLIENT_LIST"):
            data = self.prop(self.root, name, 32)
            if data:
                return [item[0] for item in struct.iter_unpack("=I", data)]
        tree = self.reply("query_tree", (U32,), self.root)
        return [item[0] for item in struct.iter_unpack("=I", tree[32 : 32 + 1024 * 4])]

    def identity(self, key):
        if not key or key == self.root:
            raise ValueError(UNAVAILABLE)
        attrs = self.reply("get_window_attributes", (U32,), key)
        if attrs[26] != 2 or attrs[27] or struct.unpack_from("=H", attrs, 12)[0] != 1:
            raise ValueError(UNAVAILABLE)
        types = self.prop(key, "_NET_WM_WINDOW_TYPE", 32)
        if types and struct.unpack_from("=I", types)[0] not in (
            self.atom("_NET_WM_WINDOW_TYPE_NORMAL"),
            self.atom("_NET_WM_WINDOW_TYPE_DIALOG"),
        ):
            raise ValueError(UNAVAILABLE)
        title = self.prop(key, "_NET_WM_NAME", 8) or self.prop(key, "WM_NAME", 8)
        if not title:
            raise ValueError(UNAVAILABLE)
        kind = self.prop(key, "WM_CLASS", 8).strip(b"\0").replace(b"\0", b" ").decode("utf-8", "replace")
        # Ask XRes for the authenticated local owner. _NET_WM_PID is client-supplied.
        spec = (U32 * 2)(key, 2)
        response = self.reply("res_query_client_ids", (U32, PTR), 1, spec)
        if len(response) != 48 or struct.unpack_from("=I", response, 36)[0] != 2:
            raise ValueError(UNAVAILABLE)
        pid = struct.unpack_from("=I", response, 44)[0]
        stat = Path(f"/proc/{pid}/stat").read_bytes()
        started = int(stat.rsplit(b")", 1)[1].split()[19])
        return _Identity(key, pid, started, title.rstrip(b"\0").decode("utf-8", "replace"), kind)

    def image(self, key):
        pixmap = _function(self.x, "xcb_generate_id", U32, PTR)(self.c)
        check = _function(self.x, "xcb_request_check", PTR, PTR, _Cookie)

        def checked(operation, kind, value):
            fn = _function(self.composite, "xcb_composite_" + operation + "_checked", _Cookie, PTR, U32, kind)
            error = check(self.c, fn(self.c, key, value))
            if error:
                self.free(error)
                raise ValueError(COMPOSITE)

        # Only the selected window can supply this pixmap. Disconnect releases the
        # automatic redirect and pixmap, including on early return or an X error.
        checked("redirect_window", U8, 0)
        checked("name_window_pixmap", U32, pixmap)
        geometry = self.reply("get_geometry", (U32,), pixmap)
        width, height = struct.unpack_from("=HH", geometry, 16)
        _dimensions(width, height)
        if geometry[1] not in (24, 32):
            raise ValueError(COMPOSITE)
        data = self.reply(
            "get_image",
            (U8, U32, ct.c_int16, ct.c_int16, U16, U16, U32),
            2,
            pixmap,
            0,
            0,
            width,
            height,
            0xFFFFFFFF,
            limit=width * height * 4,
        )
        if len(data) != 32 + width * height * 4:
            raise ValueError(COMPOSITE)
        return Image.frombytes("RGB", (width, height), memoryview(data)[32:], "raw", "BGRX")


@contextmanager
def _x11():
    display = os.environ.get("DISPLAY", "")
    if (
        os.getenv("WAYLAND_DISPLAY")
        or os.getenv("XDG_SESSION_TYPE") == "wayland"
        or not re.fullmatch(r"(?:unix)?:[0-9]+(?:\.[0-9]+)?", display)
    ):
        raise ValueError(X_REQUIRED)
    device = None
    try:
        device = _X11()
        try:
            device.open(display)
        except ValueError:
            raise ValueError(X_REQUIRED) from None
        yield device
    except (AttributeError, OSError):
        raise ValueError(X_REQUIRED) from None
    finally:
        if device and getattr(device, "c", None):
            _function(device.x, "xcb_disconnect", None, PTR)(device.c)


def windows() -> list[Window]:
    """List local choices. Pixel access begins only at an explicit preview."""
    if sys.platform == "win32":
        backend = _windows
    elif sys.platform == "linux":
        backend = _x11
    else:
        raise ValueError("Single-window sharing is unavailable on this platform.")
    items = []
    try:
        with backend() as device:
            for handle in device.candidates():
                try:
                    identity = device.identity(handle)
                except (OSError, ValueError, struct.error):
                    continue
                title = identity.title.strip()
                label = f"Window {len(items) + 1} · " + (title if len(title) <= 120 else title[:119] + "…")
                items.append(Window(label, identity, backend))
    except (AttributeError, OSError):
        raise ValueError(UNAVAILABLE) from None
    return items
