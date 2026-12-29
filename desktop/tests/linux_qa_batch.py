"""Ubuntu native multi-selection check for a trusted Freebotter workspace DEB.

Run: python3 -B desktop/tests/linux_qa_batch.py path/to/freebotter.deb
Requires the linux_smoke.py tools plus python3-gi, gir1.2-atspi-2.0 and dbus-run-session.
The test uses only an isolated Xvfb, session bus and clipboard. No screenshots.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from html import unescape
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

from short_prompt import prompt_address

FILES = ("Alpha.txt", "Bravo.txt")
FOLDERS = ("Amber", "Birch")
SECRET = "UnsharedMemo"
ADDRESS = re.compile(r"http://127\.0\.0\.1:[0-9]+/[a-zA-Z0-9_-]{22}")


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def wait_for(predicate, message):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise RuntimeError(message)


@contextmanager
def window_manager():
    """Wait for the private display to be managed before mapping any client."""
    with tempfile.TemporaryDirectory(prefix="pcp-fixture-", dir=Path.cwd()) as temp:
        ready = Path(temp) / "ready"
        manager = subprocess.Popen(
            ["openbox", "--startup", shlex.join(["touch", str(ready)])],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            wait_for(ready.is_file, "Window manager did not start.")
            yield
        finally:
            if manager.poll() is None:
                manager.terminate()
                manager.wait(timeout=10)


def get(base, url, expected=200, *, memory=False):
    check(ADDRESS.fullmatch(base) and (url == base or url.startswith(base + "/")), "Nonlocal URL")
    root = urlsplit(base)
    with closing(HTTPConnection("127.0.0.1", root.port, timeout=5)) as client:
        client.request("GET", urlsplit(url).path)
        result = client.getresponse()
        text = result.read().decode()
        check(result.status == expected, f"HTTP {result.status}, expected {expected}")
        check(
            (memory or (SECRET not in text and "NativeReminder" not in text))
            and all(value not in text for value in ("Canary.txt", "Cedar", ".hidden.txt", "HiddenData")),
            "Selection leaked",
        )
        return text


def visit(base, page, prefix):
    labels = re.findall(r"^OPEN (\d+) │ ([^\n<]+)", page, re.M)
    ((index, label),) = [(i, s) for i, s in labels if unescape(s).startswith(prefix)]
    name = re.escape(label.partition(" · ")[0])
    anchor = re.search(rf'<a href="([^"]+)">(?:OPEN {index}|{name})</a>', page)
    check(anchor, f"Missing read link for {prefix}")
    return get(base, anchor[1])


def verify(base, entries, *, write=False):
    root = get(base, base)
    check(("ACCESS WRITE ENABLED" if write else "ACCESS READ ONLY") in root, "Wrong permission")
    check("AGENT MEMORY" not in root and "SCREEN NOW" not in root, "Unexpected extra sources")
    folders = entries == FOLDERS
    listing = visit(base, root, "FILES")
    rows = re.findall(r"^OPEN \d+ │ (DIR|FILE) ([^\n<]+)", listing, re.M)
    actual = {(kind, name.partition(" · ")[0].rstrip("/")) for kind, name in rows}
    check(actual == {("DIR" if folders else "FILE", item) for item in entries}, "Wrong batch")
    for item in entries:
        page = visit(base, listing, ("DIR " if folders else "FILE ") + item)
        if folders:
            page = visit(base, page, "FILE common.txt")
        check(item + " contents" in page, "Wrong content or a duplicate basename collided")
        check(("TARGET file " in page) == write, "Incorrect file write permissions")


def clipboard():
    result = subprocess.run(
        ["xclip", "-selection", "clipboard", "-o"], capture_output=True, timeout=2, text=True
    )
    return result.stdout.strip()


def copied_prompt(previous, *, write=False, fresh=False):
    def copied():
        value = clipboard()
        if value and value != previous and "http://127.0.0.1:" in value:
            return value

    text = wait_for(copied, "Missing new local prompt")
    address = prompt_address(text, write=write)
    base, suffix, seed = address.partition("/s/")
    check(ADDRESS.fullmatch(base), "Unexpected clipboard address")
    check(bool(suffix) == fresh, "Wrong type of local link")
    if fresh:
        check(re.fullmatch(r"[a-zA-Z0-9_-]{16}", seed), "Invalid fresh view")
    check(SECRET not in text and "NativeReminder" not in text, "Memory content in a prompt")
    return text, address


def x(*args):
    subprocess.run(["xdotool", *map(str, args)], check=True, timeout=4)


def exercise():
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib

    desktop = Atspi.get_desktop(0)

    def walk(node):
        yield node
        for index in range(node.get_child_count()):
            child = node.get_child_at_index(index)
            if child:
                yield from walk(child)

    def find(names, role):
        try:
            for node in walk(desktop):
                if node.get_role_name() == role and node.get_name() in names:
                    pos = node.get_extents(Atspi.CoordType.SCREEN)
                    if pos.x >= 0 and pos.y >= 0 and pos.width and pos.height:
                        return node
        except GLib.Error:
            pass  # The WebKit document or native dialog can be replaced during a poll.

    def control(label, role="push button"):
        names = (label,) if isinstance(label, str) else label
        return wait_for(lambda: find(names, role), f"Missing native control {names}")

    def click(label, role="push button", *, ctrl=False):
        pos = control(label, role).get_extents(Atspi.CoordType.SCREEN)
        if ctrl:
            x("keydown", "ctrl")
        try:
            x("mousemove", pos.x + pos.width // 2, pos.y + pos.height // 2, "click", 1)
        finally:
            if ctrl:
                x("keyup", "ctrl")

    def fresh():
        control("Quick share")
        # Personal memory has its own explicit read/write action. Check the
        # default file grant in FileShare, never by opening a Memory share.
        click("FileShare")
        if not getattr(fresh, "toured", False):
            control("Skip tour")
            x("key", "Escape")
            fresh.toured = True
        check(
            not control("Allow write", "check box").get_state_set().contains(Atspi.StateType.CHECKED),
            "Write stayed on",
        )
        check(
            not control("Start & copy prompt").get_state_set().contains(Atspi.StateType.SENSITIVE),
            "Stale selection",
        )

    def select(entries):
        x("key", "alt+Home")
        for i, name in enumerate(entries):
            click(name, "table cell", ctrl=i > 0)
        options = (*FOLDERS, "Cedar") if entries == FOLDERS else (*FILES, "Canary.txt")
        for name in options:
            selected = control(name, "table cell").get_state_set().contains(Atspi.StateType.SELECTED)
            check(selected == (name in entries), "Native selection mismatch")

    def quick_picker(kind):
        click("Quick share")
        click("Share " + kind)
        control("Select " + kind + " to share", "file chooser")

    def batch(entries, write=False):
        kind = "folders" if entries == FOLDERS else "files"
        previous = clipboard()
        quick_picker(kind)
        select(entries)
        start = time.monotonic()
        click(("Open", "Select"))

        # No extra click in the workspace or a review dialog after the native picker.
        _, base = copied_prompt(previous, write=write)
        timing = time.monotonic() - start
        control("Stop sharing")
        verify(base, entries, write=write)
        if write:
            click("Copy read-only link")
            reader = wait_for(lambda: ADDRESS.fullmatch(clipboard()), "Missing reader address")[0]
            check(base != reader, "Writer and reader must differ")
            verify(reader, entries)
        click("Stop sharing")
        fresh()
        get(base, base, expected=404)
        if write:
            get(reader, reader, expected=404)
        print(
            f"PASS {len(entries)} {kind}, writer={write}, clipboard in {timing:.2f}s, exact scope and stop",
            flush=True,
        )
        return base

    # This is the packaged Tauri app and its private sidecar under Xvfb.
    # Mere navigation and dismissing the warning must leave the clipboard alone.
    control("Share memory")
    previous = clipboard()
    click("Share memory")
    click("Cancel")
    check(clipboard() == previous, "Cancelling changed the clipboard")
    click("Share memory")
    click("Start & copy prompt")
    control("Stop sharing")
    memory_prompt, memory_base = copied_prompt(previous, write=True)
    check("personal Freebotter memory" in memory_prompt, "Wrong personal memory prompt")
    root = get(memory_base, memory_base, memory=True)
    check(SECRET in root and "ACCESS WRITE ENABLED" in root, "Missing active memory or access")
    check("COMPOSE" in root and "RECEIPT" in root, "Missing memory write guide")
    nonce = re.search(r"NONCE: ([a-zA-Z0-9_-]{16})", root)[1]
    command = memory_base + "/n/" + nonce + "/b/note/add/NativeReminder"
    saved = json.loads(get(memory_base, command, memory=True))
    proof = json.loads(get(memory_base, memory_base + "/receipt/" + nonce, memory=True))
    check(
        saved["saved"]
        and proof["saved"]
        and proof["code"] == "RECEIPT"
        and saved["id"] == proof["id"]
        and saved["note"] == proof["note"] == "NativeReminder",
        "Memory write could not be verified",
    )
    updated = get(memory_base, memory_base, memory=True)
    check(SECRET in updated and "NativeReminder" in updated, "Incomplete live memory")
    click("Stop sharing")
    control("Share memory")
    get(memory_base, memory_base, expected=404)
    print("PASS native Memory confirmation, read/write, receipt, refresh and revocation", flush=True)
    fresh()
    for kind in ("files", "folders"):
        quick_picker(kind)
        before = clipboard()
        click("Cancel")
        fresh()
        check(clipboard() == before, "Cancellation altered clipboard")
    click("Memory")
    control("Share memory")
    # Stage a previous selection with one overlapping item. The next quick action
    # must keep Alpha, add Bravo, and leave the memo and Canary out.
    click("FileShare")
    click("Files")
    control("Open File", "file chooser")
    select(("Alpha.txt", "Canary.txt"))
    click("Open")
    control("2 selected")
    print("PASS cancelled both native dialogs and staged a mixed previous selection", flush=True)
    first = batch(FILES)
    second = batch(FOLDERS)
    get(first, first, expected=404)
    click("Allow write", "check box")
    click("Allow write for this session")
    third = batch(FILES, write=True)
    check(len({first, second, third}) == 3, "Share address reused")


def inside():
    root = Path.cwd()
    check(
        root.parent == Path("/tmp") and root.name.startswith("freebotter-batch-"), "Missing disposable root"
    )
    check(
        os.environ["DBUS_SESSION_BUS_ADDRESS"].startswith("unix:path=" + str(root) + "/"),
        "Expected private bus",
    )
    check(
        Path(os.environ["XAUTHORITY"]).is_relative_to(root)
        and re.fullmatch(r":[0-9]+", os.environ["DISPLAY"]),
        "Expected private Xvfb",
    )
    check(
        os.environ["HOME"] == str(root / "Synthetic")
        and (root / "data/cx.pcp.desktop/relay.txt").read_text() == "local",
        "Expected isolated HOME and local-only mode",
    )
    sink = subprocess.DEVNULL
    with window_manager():
        app = subprocess.Popen(
            [root / "root/usr/bin/pcp-desktop"], cwd=os.environ["HOME"], stdout=sink, stderr=sink
        )
        try:
            exercise()
            x("key", "alt+F4")
            check(app.wait(timeout=10) == 0, "App failed to exit")
        finally:
            if app.poll() is None:
                app.terminate()
                app.wait(timeout=10)


def test(package):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    from linux_smoke import Trial

    with tempfile.TemporaryDirectory(prefix="freebotter-batch-", dir="/tmp") as work:
        base = Path(work)
        trial = Trial(base)
        home = base / "Synthetic"
        home.mkdir()
        for filename in (*FILES, "Canary.txt"):
            (home / filename).write_text(filename + " contents")
        for folder in (*FOLDERS, "Cedar"):
            (home / folder).mkdir()
            (home / folder / "common.txt").write_text(folder + " contents")
            (home / folder / ".hidden.txt").write_text("HiddenData")
        trial.env.update(HOME=str(home), GTK_USE_PORTAL="0", GTK_A11Y="1", GTK_MODULES="atk-bridge")
        trial.env.pop("NO_AT_BRIDGE")
        (base / "services").mkdir()
        shutil.copyfile(
            "/usr/share/dbus-1/services/org.a11y.Bus.service", base / "services/org.a11y.Bus.service"
        )
        (base / "test-bus.conf").write_text(f"""<busconfig>
          <type>session</type><listen>unix:tmpdir={work}</listen><auth>EXTERNAL</auth>
          <servicedir>{work}/services</servicedir>
          <policy context="default"><allow send_destination="*"/><allow own="*"/><allow receive_sender="*"/></policy>
        </busconfig>""")
        trial.install(package.resolve(strict=True))
        trial.launch("accept")
        trial.owner(("add_memory", {"text": SECRET}))
        print(
            trial.run(
                "xvfb-run",
                "-a",
                "-s",
                "-screen 0 1280x960x24 -nolisten tcp",
                "dbus-run-session",
                "--config-file=" + str(base / "test-bus.conf"),
                "--",
                "python3",
                "-B",
                Path(__file__).resolve(),
                "--inside",
            )
        )
        for item in FILES:
            check((home / item).read_text() == item + " contents", "Read-only verification modified a file")
        trial.dpkg("--purge", "freebotter")


if __name__ == "__main__":
    check(os.geteuid() != 0, "Run this as an ordinary user")
    if sys.argv[1:] == ["--inside"]:
        inside()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("package", type=Path)
        test(parser.parse_args().package)
