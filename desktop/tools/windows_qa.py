"""Exercise an extracted NSIS payload as a standard Windows user, without installing it.

Run after verifying the installer. Pass its extracted folder and the trusted SHA-256
of pcp-owner.exe. All test data is disposable. Only the sidecar starts. No system
desktop, real user profile, remote relay, display or diagnostics are requested.
"""

import argparse
import asyncio
import ctypes
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from contextlib import asynccontextmanager, closing
from html import unescape
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import quote, urlsplit

from build import PROJECT, desktop_config, open_link
from windows_verify import HOST, OWNER, check_pe, digest


@asynccontextmanager
async def service(binary, folder):
    profile = folder / "Profile"
    profile.mkdir(exist_ok=True)
    env = {
        **{k: os.environ[k] for k in ("SystemRoot", "WINDIR")},
        **{k: str(profile) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP")},
        "PCP_DESKTOP_DATA_DIR": str(profile / "Data"),
    }
    worker = await asyncio.create_subprocess_exec(
        binary,
        cwd=folder,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )

    async def call(action, *, reject=False, **payload):
        frame = json.dumps(dict(action=action, payload=payload), ensure_ascii=False)
        worker.stdin.write(frame.encode() + b"\n")
        await worker.stdin.drain()
        reply = json.loads(await asyncio.wait_for(worker.stdout.readline(), 30))
        if reply.get("ok") != (not reject):
            raise AssertionError(f"Unexpected result for {action}")
        return reply.get("result")

    try:
        state = await call("state")
        if not state["safety_acknowledged"]:
            await call("acknowledge_safety", accepted=True, version=desktop_config()["version"])
        assert await call("set_relay", relay="local") == "local"
        yield call
    finally:
        worker.stdin.close()
        try:
            assert await asyncio.wait_for(worker.wait(), 12) == 0
        except TimeoutError:
            worker.kill()
            await worker.wait()
            raise


class Local:
    def __init__(self, session):
        self.reader = session["url"]
        self.writer = session["prompt"].splitlines()[-1]
        self.origin = urlsplit(self.reader)
        assert self.origin.hostname == "127.0.0.1" and self.origin.port
        assert (self.reader != self.writer) == session["write"]

    def fetch(self, url, status=200, *, method="GET", headers=None):
        target = urlsplit(url)
        assert target.scheme == "http" and target.netloc == self.origin.netloc and not target.query
        with closing(HTTPConnection("127.0.0.1", self.origin.port, timeout=8)) as client:
            client.request(method, target.path, headers=headers or {})
            reply = client.getresponse()
            if reply.status != status:
                raise AssertionError(f"Expected {status}, received {reply.status}")
            if status == 200:
                assert "no-store" in reply.getheader("cache-control", "")
            return reply.read()

    def page(self, url):
        return self.fetch(url).decode("utf-8")

    def inert(self, url):
        assert not self.fetch(url, 204, method="HEAD")
        assert not self.fetch(url, 204, headers={"Sec-Purpose": "prefetch"})
        self.fetch(url, 405, method="POST")

    def apply(self, suffix, code):
        address = self.writer + suffix
        self.fetch(self.reader + suffix, 404)
        self.inert(address)
        proof = json.loads(self.fetch(address))
        assert proof["saved"] and proof["code"] == code
        assert json.loads(self.fetch(address))["code"] == "ALREADY_APPLIED"
        receipt = "/receipt/" + suffix.split("/")[2]
        self.fetch(self.reader + receipt, 404)
        checked = json.loads(self.fetch(self.writer + receipt))
        # A newly offered nonce is independent of the completed operation.
        if "next_nonce" in proof:
            for record in (proof, checked):
                assert re.fullmatch(r"[a-zA-Z0-9_-]{16}", record.pop("next_nonce"))
        assert checked == dict(proof, code="RECEIPT")
        return proof


def named(page, label):
    for path, caption in re.findall(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>([^<]+)</a>', page):
        if unescape(caption).split(" · ")[0] == label:
            return unescape(path)
    raise AssertionError(f"Missing control {label}")


def nonce(page):
    return re.search(r"NONCE: ([a-zA-Z0-9_-]{16})", page)[1]


async def batches(binary, folder):
    roots = [folder / "Fjord Å", folder / "山"]
    for root in roots:
        root.mkdir()
        (root / "README.md").write_bytes(root.name.encode())
        (root / ".hidden").write_bytes(b"NOT_SELECTED")
    async with service(binary, folder) as call:
        await call("select_files", paths=[str(roots[0]), str(folder / "missing")], reject=True)
        assert not (await call("state"))["files"]
        rows = await call("select_files", paths=list(map(str, roots)))
        assert {r["name"] for r in rows} == {root.name + "/README.md" for root in roots}
        client = Local(await call("start", files=[r["id"] for r in rows], ttl=300))
        page = client.page(open_link(client.page(client.reader), "FILES"))
        for root in roots:
            branch = client.page(open_link(page, f"DIR {root.name}/"))
            assert ".hidden" not in branch and str(folder) not in branch
            doc = client.page(open_link(branch, "FILE README.md"))
            assert client.fetch(open_link(doc, "DOWNLOAD")) == root.name.encode()
        await call("stop")
        await call("forget_files", ids=[r["id"] for r in rows])
        selected = [str(root / "README.md") for root in roots]
        rows = await call("select_files", paths=selected)
        assert len(rows) == 2 and len({r["name"] for r in rows}) == 2
        repeat = await call("select_files", paths=selected)
        assert repeat == rows
        assert (await call("state"))["files"] == rows

        # Two same-named folders must retain their own children, even when
        # their files have identical contents. Parent names stay private.
        archives = [root / "Archive" for root in roots]
        for archive in archives:
            archive.mkdir()
            (archive / "same.txt").write_bytes(b"identical")
        for action in ("select_files", "add_uploads"):
            batch = await call(action, paths=list(map(str, archives)))
            assert len(batch) == 2
            assert {item["name"] for item in batch} == {"Archive/same.txt", "Archive (2)/same.txt"}
            client = Local(await call("start", files=[item["id"] for item in batch], ttl=300))
            listing = client.page(open_link(client.page(client.reader), "FILES"))
            assert all(root.name not in listing for root in roots)
            for label in ("DIR Archive/", "DIR Archive (2)/"):
                page = client.page(open_link(listing, label))
                assert "FILE same.txt" in page
            await call("stop")
            if action == "select_files":
                await call("forget_files", ids=[item["id"] for item in batch])


async def compose(binary, folder):
    async with service(binary, folder) as call:
        client = Local(await call("start", ttl=300, write=True))
        editor = client.page(client.writer)
        for step in (
            "COMPOSE",
            "CUSTOM WORD",
            *("LETTER " + c for c in "Erfolg"),
            "PREVIEW EXACT",
            "SAVE NOTE",
        ):
            editor = client.page(named(editor, step))
        confirmation = named(editor, "CONFIRM SAVE")
        assert confirmation.startswith(client.writer + "/")
        client.inert(confirmation)
        client.fetch(confirmation.replace(client.writer, client.reader, 1), 404)
        assert not (await call("state"))["memories"]
        pages = await asyncio.gather(*(asyncio.to_thread(client.page, confirmation) for _ in range(2)))
        for page in pages:
            assert "SAVED AND VERIFIED" in page and "note.1" in page
            receipt = json.loads(client.fetch(named(page, "RECEIPT")))
            assert receipt["saved"] and receipt["code"] == "RECEIPT" and receipt["note"] == "Erfolg"
        assert (await call("state"))["memories"] == [dict(id="1", text="Erfolg")]
        await call("stop")
        client.fetch(confirmation, 404)


async def projects(binary, folder):
    source = folder / "预算 ü.txt"
    fixed = "Entwurf · 470 €".encode()
    source.write_bytes(fixed)
    async with service(binary, folder) as call:
        private = await call("add_memory", text="PERSONAL_ONLY")
        (original,) = await call("add_uploads", paths=[str(source)])
        key = (await call("create_project", name="Fjord Å"))["id"]
        first = await call("add_memory", text="Fjord")
        assert private == first
        await call("add_memory", text="NOT_SELECTED")
        (copy,) = await call("project_drop", paths=[str(source)], project_id=key)
        assert copy["id"] != original["id"]
        source.write_bytes(b"later edit")
        (entry,) = await call("select_files", paths=[str(source)])
        await call("start", files=[copy["id"]], reject=True)
        await call("start", project_id=key, files=[original["id"]], reject=True)
        session = await call(
            "start",
            project_id=key,
            memories=[first],
            files=[copy["id"], entry["id"]],
            collaborate=True,
            write=True,
            ttl=300,
        )
        client = Local(session)
        await call("select_project", id=None, reject=True)
        view = client.page(client.reader)
        assert all(value not in view for value in ("PERSONAL_ONLY", "NOT_SELECTED", "COMPOSE", client.writer))
        editor = client.page(client.writer)
        listing = client.page(open_link(editor, "FILES"))
        snapshot = client.page(open_link(listing, "FILE " + copy["name"]))
        assert "Fixed upload" in snapshot and "TARGET file" not in snapshot
        assert client.fetch(open_link(snapshot, "DOWNLOAD")) == fixed
        selected = open_link(listing, "FILE " + entry["name"])
        target = re.search(r"TARGET file ([\w-]{22})", client.page(selected))[1]
        for op, text, expected in (
            ("replace", "Änderung", "Änderung"),
            ("append", "\n437 €", "Änderung\n437 €"),
            ("clear", "", ""),
        ):
            suffix = f"/n/{nonce(client.page(client.writer))}/b/files/{op}/{target}"
            if text:
                suffix += "/" + quote(text, safe="")
            result = client.apply(suffix, "FILE_UPDATED")
            assert source.read_bytes() == expected.encode()
            target = result["target"]
        source.write_bytes(b"external change")
        client.fetch(client.writer + f"/n/{nonce(client.page(client.writer))}/b/files/clear/{target}", 409)
        assert source.read_bytes() == b"external change"
        text = "Beschlossen · 437 €"
        suffix = f"/n/{nonce(client.page(client.writer))}/b/note/add/" + quote(text, safe="")
        saved = client.apply(suffix, "NOTE_CREATED")
        client.fetch(client.writer + suffix + "x", 409)
        assert saved["note"] == text and text in client.page(named(view, "REFRESH"))
        await call("stop")
        for url in (client.reader, client.writer, selected, named(view, "REFRESH")):
            client.fetch(url, 404)

    async with service(binary, folder) as call:
        state = await call("state")
        assert state["project"] is None and state["uploads"] == [original]
        assert state["memories"] == [dict(id=private, text="PERSONAL_ONLY")]
        await call("select_project", id=key)
        state = await call("state")
        assert state["uploads"] == [copy] and not state["files"]
        assert [m["text"] for m in state["memories"]].count(text) == 1
        reader = Local(await call("start", project_id=key, memories=[saved["id"]], files=[copy["id"]]))
        new_view = reader.page(reader.reader)
        assert reader.reader != client.reader and text in new_view and "NOT_SELECTED" not in new_view
        files = reader.page(open_link(new_view, "FILES"))
        doc = reader.page(open_link(files, "FILE " + copy["name"]))
        assert reader.fetch(open_link(doc, "DOWNLOAD")) == fixed
        await call("stop")


async def scoped_commands(binary, folder):
    selection = folder / "Unterlagen"
    selection.mkdir()
    source = selection / "Fjord Å.txt"
    source.write_bytes("Vorschlag 470\nFreigabe 437 €".encode())
    (selection / ".hidden.txt").write_bytes(b"MARKER")
    (folder / "outside.txt").write_bytes(b"MARKER")
    async with service(binary, folder) as call:
        client = Local(await call("start", terminal=True, folder=str(selection), write=True, ttl=300))

        def run(command):
            suffix = f"/n/{secrets.token_urlsafe(12)}/b/terminal/run/" + quote(command, safe="")
            return client.page(client.writer + suffix)

        def plan(command):
            preview = run(command)
            return re.search(r"GET B(/n/[\w-]{16}/b/terminal/apply/[\w-]{22})", preview)[1]

        matches = run("find . -name '*.txt'")
        assert source.name in matches and ".hidden.txt" not in matches and "outside.txt" not in matches
        filtered = run("cat 'Fjord Å.txt' | grep -i freigabe")
        assert "Freigabe 437 €" in filtered and "Vorschlag" not in filtered
        for path in (".hidden.txt", "../outside.txt"):
            result = run("cat " + path)
            assert "COMMAND REJECTED" in result and "MARKER" not in result
        destination = selection / "Kopie"
        mkdir = plan("mkdir Kopie")
        assert not destination.exists()
        client.apply(mkdir, "PLAN_APPLIED")
        stale = plan("cp 'Fjord Å.txt' Kopie/Plan.txt")
        source.write_bytes(b"revised")
        client.fetch(client.writer + stale, 409)
        assert not (destination / "Plan.txt").exists()
        client.apply(plan("cp 'Fjord Å.txt' Kopie/Plan.txt"), "PLAN_APPLIED")
        assert (destination / "Plan.txt").read_bytes() == source.read_bytes() == b"revised"
        await call("stop")


async def expiry(binary, folder):
    async with service(binary, folder) as call:
        started = time.monotonic()
        client = Local(await call("start", ttl=300, write=True))
        first = client.page(client.writer)
        retry = named(first, "REFRESH")
        for second in (110, 210, 294, 304):
            await asyncio.sleep(max(0, started + second - time.monotonic()))
            for url in (client.reader, client.writer, retry):
                client.fetch(url, 200 if second < 300 else 404)
        client.fetch(client.writer + f"/n/{nonce(first)}/b/note/add/expired", 404)
        state = await call("state")
        assert state["session"] is None and not state["memories"] and "expired" in state["ended"]
        fresh = Local(await call("start", ttl=300, write=True))
        assert fresh.reader != client.reader and fresh.writer != client.writer
        client.fetch(client.reader, 404)
        fresh.fetch(fresh.reader)
        await call("stop")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path)
    parser.add_argument("--owner-sha256", required=True)
    parser.add_argument("--expiry", action="store_true", help="Include a real five-minute expiry test")
    args = parser.parse_args()
    if not __debug__ or os.name != "nt" or ctypes.windll.shell32.IsUserAnAdmin():
        raise SystemExit("Use standard-user Windows Python with assertions enabled.")
    owner = args.payload.resolve(strict=True) / OWNER
    if owner.is_symlink() or digest(owner) != args.owner_sha256.lower():
        raise SystemExit("Unexpected owner binary.")
    check_pe(owner, 3)
    check_pe(owner.with_name(HOST), 2)
    jobs = [batches, projects, compose, scoped_commands]
    if args.expiry:
        jobs.append(expiry)
    for job in jobs:
        with tempfile.TemporaryDirectory(prefix="Freebotter QA ", dir=PROJECT) as tmp:
            asyncio.run(job(owner, Path(tmp).resolve()))
            print(f"{job.__name__} passed", flush=True)


if __name__ == "__main__":
    main()
