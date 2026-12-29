"""Mac picker transport. The signed Freebotter process owns ScreenCaptureKit and its filter."""

from __future__ import annotations

import asyncio
import base64
import os
import re
import socket
import sys
from contextlib import suppress
from dataclasses import dataclass, field
from typing import ClassVar

UNAVAILABLE = "The shared source is no longer available. Choose it again in the macOS picker."
CANCELED = "No source selected. Choose a window or display in the macOS picker."
DISCONNECTED = "Screen sharing is unavailable. Quit Freebotter and reopen the app from Applications."
MAX_FRAME = 8 * 1024 * 1024
ACCESS_STAGES = ("picker", "list", "output", "start", "direct", "stream")
ERRORS = {
    **{
        "access" + stage: (
            "macOS denied screen capture. No new image was shared. Check the recording permission "
            f"for this copy of Freebotter. Code SC-ACCESS-{stage.upper()}."
        )
        for stage in ACCESS_STAGES
    },
    "cancelled": CANCELED,
    "denied": "macOS denied capture after selection. Quit Freebotter completely and reopen it from Applications. If this continues, report code SC-ACCESS.",
    "entitlement": "macOS rejected this build’s capture entitlement. Report code SC-ENTITLEMENT.",
    "timeout": "The macOS picker or preview timed out. Choose the source again.",
    "unavailable": UNAVAILABLE,
    "changed": "The selected source changed. Preview it again before sharing.",
    "unsupported": "The system sharing picker requires macOS 14 or later.",
    "failed": "Freebotter couldn’t start a preview of this source. Try a visible window or display. Code SC-PREVIEW.",
}


class CaptureBridge:
    """One anonymous socket pair inherited from the desktop host. No listening address."""

    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
        self.sequence = 0
        self.pending = {}
        self.receiver = asyncio.create_task(self._receive())

    @classmethod
    async def from_parent(cls):
        if sys.platform != "darwin":
            return None
        raw = os.environ.pop("FREEBOTTER_CAPTURE_FD", "")
        if not raw.isdecimal() or len(raw) > 9 or int(raw) < 3:
            return None
        try:
            channel = socket.socket(fileno=int(raw))
            try:
                channel.set_inheritable(False)
                if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_STREAM:
                    channel.close()
                    return None
                channel.getpeername()
                streams = await asyncio.open_connection(sock=channel, limit=128)
            except BaseException:
                channel.close()
                raise
            return cls(*streams)
        except (OSError, ValueError):
            return None

    @property
    def connected(self):
        return not self.receiver.done() and not self.writer.is_closing()

    def new_id(self):
        if not self.connected or self.sequence >= 2147483647:
            raise ValueError(DISCONNECTED)
        self.sequence += 1
        return self.sequence

    async def _receive(self):
        try:
            while True:
                header = await self.reader.readline()
                match = re.fullmatch(rb"([1-9][0-9]{0,9}) ([a-z]+) (0|[1-9][0-9]{0,6})\n", header)
                if not match:
                    return
                key, status, length = int(match[1]), match[2].decode("ascii"), int(match[3])
                if key > self.sequence or length > MAX_FRAME or (status == "ok") != bool(length):
                    return
                payload = await self.reader.readexactly(length)
                waiter = self.pending.get(key)
                if waiter and not waiter.done():
                    waiter.set_result((status, payload))
                # A cancelled session's late frame must never become the next preview.
                del payload, waiter
        except (OSError, EOFError, ValueError):
            pass
        finally:
            self.writer.close()
            for waiter in self.pending.values():
                if not waiter.done():
                    waiter.set_exception(ValueError(DISCONNECTED))

    async def request(self, key, verb):
        if (
            not self.connected
            or key in self.pending
            or verb not in {"window", "display", "frame", "start", "ping"}
        ):
            raise ValueError(DISCONNECTED)
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = future
        try:
            async with asyncio.timeout(52 if verb in ("window", "display") else 7):
                self.writer.write(f"{key} {verb}\n".encode("ascii"))
                await self.writer.drain()
                status, payload = await future
        except TimeoutError:
            raise ValueError(ERRORS["timeout"]) from None
        except (OSError, RuntimeError):
            raise ValueError(DISCONNECTED) from None
        finally:
            self.pending.pop(key, None)
        if status in ERRORS:
            raise ValueError(ERRORS[status])
        if verb in ("start", "ping"):
            if status != "ready":
                raise ValueError(DISCONNECTED)
            return None
        if (
            status != "ok"
            or len(payload) < 5
            or not payload.startswith(b"\xff\xd8\xff")
            or not payload.endswith(b"\xff\xd9")
        ):
            raise ValueError(UNAVAILABLE)
        return base64.b64encode(payload).decode("ascii")

    async def release(self, key):
        waiter = self.pending.get(key)
        if waiter and not waiter.done():
            waiter.set_exception(ValueError(UNAVAILABLE))
        if self.connected:
            with suppress(OSError, RuntimeError, TimeoutError):
                async with asyncio.timeout(1):
                    self.writer.write(f"{key} close\n".encode("ascii"))
                    await self.writer.drain()

    async def shutdown(self):
        # The frozen launcher's parent may still have the inherited descriptor.
        sock = self.writer.get_extra_info("socket")
        if sock:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        self.writer.close()
        self.receiver.cancel()
        with suppress(asyncio.CancelledError, OSError):
            await self.receiver
        with suppress(OSError):
            await self.writer.wait_closed()


@dataclass(slots=True)
class Picker:
    """Only explicit local previews can present the system picker."""

    kind: str
    bridge: CaptureBridge | None = field(default=None, repr=False)
    picker: ClassVar[bool] = True
    live: ClassVar[bool] = True
    _session: int | None = field(default=None, init=False)
    _reviewed: bool = field(default=False, init=False)
    _active: bool = field(default=False, init=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)

    def __post_init__(self):
        if self.kind not in ("window", "display"):
            raise ValueError(UNAVAILABLE)

    @property
    def ready(self):
        return (
            self._reviewed and self._session is not None and self.bridge is not None and self.bridge.connected
        )

    @property
    def label(self):
        if self.ready:
            return f"{self.kind.capitalize()} selected in macOS"
        return f"Choose a {self.kind} in macOS"

    async def close(self):
        self._reviewed = False
        self._active = False
        key, self._session = self._session, None
        if key is not None:
            await self.bridge.release(key)

    async def _exchange(self, verb):
        key = self._session
        try:
            frame = await self.bridge.request(key, verb)
            if self._session != key:
                raise ValueError(UNAVAILABLE)
            return frame
        except (ValueError, asyncio.CancelledError):
            await self.close()
            raise

    async def preview(self):
        async with self._lock:
            await self.close()
            if self.bridge is None:
                raise ValueError(DISCONNECTED)
            self._session = self.bridge.new_id()
            frame = await self._exchange(self.kind)
            self._reviewed = True
            return "data:image/jpeg;base64," + frame

    async def start(self):
        async with self._lock:
            if not self.ready:
                raise ValueError(UNAVAILABLE)
            await self._exchange("start")
            self._active = True

    async def read(self):
        async with self._lock:
            if not self.ready or not self._active:
                raise ValueError(UNAVAILABLE)
            return {"mime": "image/jpeg", "data": await self._exchange("frame")}
