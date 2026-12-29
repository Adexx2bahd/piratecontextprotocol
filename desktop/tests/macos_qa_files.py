"""Exercise the bundled macOS owner on an isolated fixture beneath the /Users firmlink.

Usage: python3 macos_qa_files.py --owner /path/to/Freebotter.app/Contents/MacOS/pcp-owner
Only a new synthetic subdirectory is shared, using the owner's private loopback listener.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import stat
import sys
import tempfile
import unicodedata
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import quote, urlsplit


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def request(base, suffix="", expected=200):
    check(re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/[a-zA-Z0-9_-]{22}", base), "Expected loopback only")
    address = urlsplit(base)
    with closing(HTTPConnection("127.0.0.1", address.port, timeout=6)) as client:
        client.request("GET", address.path + suffix)
        result = client.getresponse()
        text = result.read().decode()
        check(result.status == expected, f"Unexpected response status {result.status} instead of {expected}")
        check("UNSHARED_DATA" not in text and "/Users/Shared" not in text, "Private material escaped")
        return text


def run(base, command):
    template = re.search(r"GET B(/n/[a-zA-Z0-9_-]{16}/b/terminal/run/)\{command\}", request(base))
    check(template, "Missing terminal command template")
    return request(base, template[1] + quote(command, safe=""))


def plan(text):
    route = re.search(r"GET B(/n/([a-zA-Z0-9_-]{16})/b/terminal/apply/[a-zA-Z0-9_-]{22})", text)
    check(route, "Missing apply preview")
    return route[1], "/receipt/" + route[2]


async def exercise(owner, folder):
    async def call(action, *, ok=True, **payload):
        owner.stdin.write(json.dumps(dict(action=action, payload=payload)).encode() + b"\n")
        await owner.stdin.drain()
        reply = json.loads(await asyncio.wait_for(owner.stdout.readline(), 30))
        check(reply.get("ok") is ok, f"Unexpected response for {action}")
        return reply.get("result")

    state = await call("state")
    check(state["relay"] == "local" and not state["session"] and not state["memories"], "Not isolated")
    for item in (folder / "Alias", folder / "Hidden", folder / "NoRead"):
        await call("start", folder=str(item), terminal=True, ttl=300, ok=False)
    share = await call("start", folder=str(folder), terminal=True, ttl=300, write=True)
    check(share["folder"] and share["write"] and share["terminal"], "Missing folder mode")
    reader = share["url"]
    writer = share["prompt"].splitlines()[-1]
    check(reader != writer, "Read and write roles must be separate")
    listing = run(reader, "ls")
    for hidden in ("Hidden", "Alias", "linked.txt", ".dot.txt", "credentials.txt", "linked-again.txt"):
        check(hidden not in listing, "Excluded item in listing")
    check("Allowed/" in listing, "Missing visible folder")
    for command in ("ls NoRead", "ls Alias", "ls Hidden", "cat ../outside.txt", "cat linked.txt"):
        check("COMMAND REJECTED" in run(reader, command), "Unexpected permission")
    check("Approved 437" in run(reader, "cat Allowed/test.txt"), "Sibling denial broke a valid read")
    names = unicodedata.normalize("NFC", run(reader, "ls Allowed"))
    check("Überblick 路.md" in names, "Incorrect Unicode file name")
    print("PASS /Users selection, visible sibling, denied folder, hidden flags, links and Unicode")
    src = folder / "Allowed/test.txt"
    path, receipt = plan(run(writer, "cp Allowed/test.txt copied.txt"))
    check(not (folder / "copied.txt").exists(), "Preview performed a write")
    request(reader, path, 404)
    src.write_bytes(b"Approved 503")
    request(writer, path, 409)
    request(writer, receipt, 409)
    check(not (folder / "copied.txt").exists(), "Changed source was copied")
    path, receipt = plan(run(writer, "cp Allowed/test.txt copied.txt"))
    check(json.loads(request(writer, path))["code"] == "PLAN_APPLIED", "Copy failed")
    check(json.loads(request(writer, path))["code"] == "ALREADY_APPLIED", "Retry not idempotent")
    check(json.loads(request(writer, receipt))["code"] == "RECEIPT", "Missing receipt")
    check(src.read_bytes() == (folder / "copied.txt").read_bytes() == b"Approved 503", "Copy mismatch")
    print("PASS stale source, explicit plan, no clobber and receipt")
    original = folder.with_name("Original")
    folder.rename(original)
    folder.mkdir()
    (folder / "replacement.txt").write_text("UNSHARED_DATA")
    request(reader, "", 404)
    request(writer, "", 404)
    await call("stop")
    request(reader, "", 404)
    request(writer, receipt, 404)
    print("PASS replacing the selected root, stopping and revoking the receipt")


async def test(executable, work):
    data = work / "Data"
    home = work / "SyntheticHome"
    folder = work / "Selection"
    for path in (home, data, folder):
        path.mkdir(mode=0o700)
    (data / "relay.txt").write_text("local")
    allowed = folder / "Allowed"
    hidden = folder / "Hidden"
    denied = folder / "NoRead"
    for path in (allowed, hidden, denied):
        path.mkdir()
    (allowed / "test.txt").write_bytes(b"Approved 437")
    (allowed / "Überblick 路.md").write_bytes(b"Test")
    (hidden / "hidden.txt").write_bytes(b"UNSHARED_DATA")
    (denied / "denied.txt").write_bytes(b"UNSHARED_DATA")
    (folder / "Alias").symlink_to(home, target_is_directory=True)
    for path in (
        work / "outside.txt",
        folder / ".dot.txt",
        folder / "credentials.txt",
        folder / "linked.txt",
    ):
        path.write_bytes(b"UNSHARED_DATA")
    os.link(folder / "linked.txt", folder / "linked-again.txt")
    os.chflags(hidden, stat.UF_HIDDEN)
    env = dict(
        PATH="/usr/bin:/bin",
        HOME=str(home),
        CFFIXED_USER_HOME=str(home),
        TMPDIR=str(work),
        PCP_DESKTOP_DATA_DIR=str(data),
    )
    owner = await asyncio.create_subprocess_exec(
        executable,
        cwd=work,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        denied.chmod(0)
        await exercise(owner, folder)
    finally:
        owner.stdin.close()
        try:
            await asyncio.wait_for(owner.wait(), timeout=12)
        except asyncio.TimeoutError:
            owner.kill()
            await owner.wait()
        # The root can have moved during the replacement check.
        for root in (folder, work / "Original"):
            if (root / "NoRead").is_dir():
                (root / "NoRead").chmod(0o700)
    check(owner.returncode == 0, "Owner failed to exit")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=Path, required=True)
    args = parser.parse_args()
    check(sys.platform == "darwin" and os.geteuid() != 0, "Use a standard user on macOS")
    check(
        args.owner.name == "pcp-owner" and not args.owner.is_symlink() and args.owner.is_file(),
        "Expected an owner binary",
    )
    with tempfile.TemporaryDirectory(prefix="Freebotter-QA-", dir="/Users/Shared") as temp:
        asyncio.run(test(args.owner.resolve(), Path(temp)))
