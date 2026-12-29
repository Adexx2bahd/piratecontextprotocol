"""Check the frozen Freebotter capture client with a synthetic socket peer on macOS 14+.

Run with --owner /path/to/Freebotter.app/Contents/MacOS/pcp-owner [--linger 46].
The GUI, system picker and ScreenCaptureKit are never invoked. No external relay is used.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import platform
import plistlib
import re
import socket
import sys
import tempfile
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

# Three synthetic 8×8 grayscale JPEGs. No dependency on an image library in the test runner.
PREFIX = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwg"
    "JC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAAIAAgBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAA"
)
PREVIEW, FIRST, NEXT = (
    base64.b64decode(PREFIX + tail, validate=True)
    for tail in (
        "B//EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AMX//2Q==",
        "A//EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8Ad//Z",
        "B//EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8ATX//2Q==",
    )
)


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def validate(owner):
    major = platform.mac_ver()[0].partition(".")[0] if sys.platform == "darwin" else ""
    check(major.isdecimal() and int(major) >= 14, "Requires macOS 14+.")
    check(
        owner.name == "pcp-owner" and not owner.is_symlink() and owner.is_file(),
        "Expected the bundled owner.",
    )
    contents = owner.parent.parent
    check(contents.name == "Contents" and owner.parent.name == "MacOS", "Expected an app bundle.")
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    version = info.get("CFBundleShortVersionString", "")
    check(
        info.get("CFBundleIdentifier") == "cx.pcp.desktop"
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        and tuple(map(int, version.split("."))) >= (0, 6, 1),
        "Requires a Freebotter bundle from version 0.6.1.",
    )
    print("Checking packaged owner", version, flush=True)


class Peer:
    """Only reply to a scheduled request. A refresh or a failed read cannot initiate selection."""

    def __init__(self):
        self.pings = 0
        self.pending = None
        self.session = None
        self.started = False
        self.closed = asyncio.Event()
        self.seen = set()

    def expect(self, verb, status, data=b""):
        check(self.pending is None, "A previous request did not reach the synthetic peer.")
        self.pending = (verb, status, data)

    async def serve(self, sock):
        reader, writer = await asyncio.open_unix_connection(sock=sock, limit=128)
        try:
            while line := await reader.readline():
                request = re.fullmatch(rb"([1-9][0-9]*) (window|display|ping|frame|start|close)\n", line)
                check(request, "Unexpected capture protocol.")
                sid, verb = int(request[1]), request[2].decode("ascii")
                if verb == "ping":
                    self.pings += 1
                    status, data = "ready", b""
                elif verb == "close":
                    check(sid in self.seen, "Closed an unknown picker.")
                    if sid == self.session:
                        self.session = None
                        self.started = False
                        self.closed.set()
                    continue
                else:
                    check(self.pending and self.pending[0] == verb, "Unexpected capture request: " + verb)
                    _, status, data = self.pending
                    self.pending = None
                    if verb in ("window", "display"):
                        check(self.session is None and sid not in self.seen, "Picker was reused or leaked.")
                        self.seen.add(sid)
                        if status == "ok":
                            self.session = sid
                            self.closed.clear()
                    else:
                        check(self.session == sid, "Selection changed between preview and read.")
                        check(self.started == (verb == "frame"), "Invalid capture activation order.")
                        if verb == "start":
                            self.started = status == "ready"
                writer.write(f"{sid} {status} {len(data)}\n".encode("ascii") + data)
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()


def request(base, url, method, headers, expected):
    target = urlsplit(url)
    check(
        re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/[a-zA-Z0-9_-]{22}", base)
        and (url == base or url.startswith(base + "/"))
        and target.netloc == urlsplit(base).netloc,
        "Rejected a link outside the isolated loopback session.",
    )
    with closing(HTTPConnection("127.0.0.1", target.port, timeout=10)) as client:
        client.request(method, target.path, headers=headers)
        response = client.getresponse()
        check(response.status == expected, f"Expected HTTP {expected}, received {response.status}.")
        if expected == 200:
            check("no-store" in response.getheader("Cache-Control", ""), "Missing cache protection.")
        return response.read()


def link(page, caption):
    match = re.search(rb'<a href="([^"]+)">' + caption.encode() + b"</a>", page)
    check(match, "Missing control: " + caption)
    return match[1].decode("ascii")


async def exercise(owner, peer, linger):
    async def call(action, *, ok=True, **payload):
        owner.stdin.write(json.dumps(dict(action=action, payload=payload)).encode() + b"\n")
        await owner.stdin.drain()
        reply = json.loads(await asyncio.wait_for(owner.stdout.readline(), 25))
        check(reply.get("ok") is ok, f"Unexpected owner response for {action}.")
        check(peer.pending is None, f"{action} did not reach the capture socket.")
        return reply.get("result")

    # Fail closed before any source-related call, even if an old sidecar is copied into a new app.
    status = await call("capture_status")
    check(status.get("bridge") is True and peer.pings > 0, "Capture socket ping failed. No source requested.")
    state = await call("state", brief=True)
    check(state["relay"] == "local" and state["session"] is None, "Expected a new loopback-only workspace.")
    print("Frozen owner answered capture_status through the inherited socket.", flush=True)

    async def preview(kind, status="ok"):
        (choice,) = await call("screens", kind=kind)
        check(choice.get("picker") and choice["live"] and choice["kind"] == kind, "Missing picker.")
        key = choice["id"]
        await call("preview", screen=key, ok=False)
        peer.expect(kind, status, PREVIEW if status == "ok" else b"")
        result = await call("screen_preview", id=key, ok=status == "ok")
        if status != "ok":
            await call("start", screen=key, ttl=300, ok=False)
            return
        expected = "data:image/jpeg;base64," + base64.b64encode(PREVIEW).decode()
        check(result["image"] == expected and result["kind"] == kind, "Wrong local preview.")
        check((await call("preview", screen=key))["ttl"] == 300, "Preview lost its selected source.")
        return key

    for error in (
        "cancelled",
        "denied",
        "timeout",
        "failed",
        "unavailable",
        "accessdirect",
        "accessstart",
        "accesslist",
    ):
        await preview("window", error)
    key = await preview("display")
    await call("screen_preview", id=None)
    await asyncio.wait_for(peer.closed.wait(), 2)
    await call("start", screen=key, ttl=300, ok=False)
    key = await preview("window")
    peer.expect("start", "changed")
    await call("start", screen=key, ttl=300, ok=False)
    await asyncio.wait_for(peer.closed.wait(), 2)
    check((await call("state", brief=True))["session"] is None, "A changed source was published.")
    print("Failed, cancelled and changed selections did not start a share.", flush=True)

    for kind in ("window", "display"):
        key = await preview(kind)
        peer.expect("start", "ready")
        session = await call("start", screen=key, ttl=300)
        check(session["liveScreen"] and not session["write"], "Unexpected screen access.")
        base = session["url"]

        async def get(url, expected=200, method="GET", **headers):
            result = await asyncio.to_thread(request, base, url, method, headers, expected)
            check(peer.pending is None, "Image response did not request a fresh frame.")
            return result

        page = await get(base)
        now, report = link(page, "SCREEN NOW"), link(page, "FRAME CHECK")
        await get(now, 204, "HEAD")
        await get(now, 204, Purpose="preview")
        check(b"No capture verified" in await get(report), "Preview counted as a live reader frame.")
        peer.expect("frame", "ok", FIRST)
        check(await get(now) == FIRST, "Reader received stale preview bytes.")
        check(b"CAPTURED_AT " in await get(report), "Missing first capture time.")
        if kind == "window" and linger:
            await asyncio.sleep(linger)
        for image, marker in ((NEXT, b"Image bytes changed"), (NEXT, b"Same image bytes")):
            page = await get(link(page, "NEXT FRAME"))
            current, current_report = link(page, "SCREEN NOW"), link(page, "FRAME CHECK")
            check(current != now and current_report != report, "Frame addresses were reused.")
            check(b"No capture verified" in await get(current_report), "Fresh check contains an old result.")
            peer.expect("frame", "ok", image)
            check(await get(current) == image and marker in await get(current_report), "Frame mismatch.")
            now, report = current, current_report
        if kind == "display":
            peer.expect("frame", "changed")
            await get(now, 404)
            await get(now, 404)
        await call("stop")
        await asyncio.wait_for(peer.closed.wait(), 2)
        for url in (base, now, report):
            await get(url, 404)
        print(kind, "OK · preview, activation, refresh, frame checks and revocation", flush=True)


async def run(owner_path, work, linger):
    data = work / "data"
    data.mkdir()
    (data / "relay.txt").write_text("local")
    peer = Peer()
    parent, child = socket.socketpair()
    with parent, child:
        env = dict(
            PATH="/usr/bin:/bin",
            HOME=str(work),
            CFFIXED_USER_HOME=str(work),
            TMPDIR=str(work),
            PCP_DESKTOP_DATA_DIR=str(data),
            FREEBOTTER_CAPTURE_FD=str(child.fileno()),
        )
        owner = await asyncio.create_subprocess_exec(
            str(owner_path),
            cwd=work,
            env=env,
            pass_fds=(child.fileno(),),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=20 * 1024**2,
        )
        child.close()
        server = asyncio.create_task(peer.serve(parent))
        scenario = asyncio.create_task(exercise(owner, peer, linger))
        try:
            await asyncio.wait((server, scenario), return_when=asyncio.FIRST_COMPLETED)
            if server.done():
                await server
                raise RuntimeError("The capture socket closed before the test ended.")
            await scenario
        finally:
            scenario.cancel()
            owner.stdin.close()
            try:
                await asyncio.wait_for(owner.wait(), timeout=10)
            except asyncio.TimeoutError:
                owner.kill()
                await owner.wait()
            server.cancel()
            await asyncio.gather(scenario, server, return_exceptions=True)
        check(owner.returncode == 0, "Owner did not exit cleanly.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=Path, required=True)
    parser.add_argument(
        "--linger", type=int, default=0, help="Seconds to hold the window session between reads."
    )
    args = parser.parse_args()
    check(0 <= args.linger <= 180, "Use a delay between 0 and 180 seconds.")
    validate(args.owner)
    with tempfile.TemporaryDirectory(prefix="freebotter-capture-") as work:
        asyncio.run(run(args.owner.resolve(), Path(work).resolve(), args.linger))
    print("Synthetic picker smoke passed. Native selection and OS authorization were not exercised.")


if __name__ == "__main__":
    main()
