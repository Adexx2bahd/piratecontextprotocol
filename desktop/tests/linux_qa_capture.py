"""Packaged Linux X11 capture test. Only run inside a fresh, private Xvfb.

Use python3 -B desktop/tests/linux_qa_capture.py path/to/freebotter.deb
Requires python3-pil and the test tools listed in linux_qa_batch.py.
All sessions stay on loopback. No frames are written to disk.
"""

import argparse
import base64
import hashlib
import io
import json
import os
import re
import secrets
import select
import shutil
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

from linux_qa_batch import ADDRESS, check, clipboard, copied_prompt, wait_for, window_manager, x

# A separate X client gives XRes a real window owner. Its only inputs are commands
# to repaint or move two flat test surfaces on the private Xvfb.
CLIENT = """
import ctypes as c
import sys
x = c.CDLL("libX11.so.6")
P, U, I = c.c_void_p, c.c_ulong, c.c_int
def api(name, result, *args):
    method = getattr(x, name)
    method.restype, method.argtypes = result, [P, *args]
    return lambda *values: method(display, *values)
x.XOpenDisplay.restype = P
display = x.XOpenDisplay(None)
assert display
root = api("XDefaultRootWindow", U)()
def show(name, left, colour):
    wid = api("XCreateSimpleWindow", U, U, I, I, I, I, I, U, U)(root,left,30,200,120,0,0,colour)
    api("XStoreName", I, U, c.c_char_p)(wid,name)
    api("XMapWindow", I, U)(wid)
    return wid
chosen = show(b"Fjord board", 30, 0xff0000)
if "single" not in sys.argv:
    other = show(b"Other board", 300, 0x00ff00)
    show(b"Freebotter synthetic",550,0xffff00)
while True:
    api("XSync", I, I)(0)
    print("ready",flush=True)
    cmd = input()
    if cmd == "done": break
    if cmd in ("red", "blue"):
        api("XSetWindowBackground", I, U, U)(chosen,0xff0000 if cmd=="red" else 0x0000ff)
        api("XClearWindow", I, U)(chosen)
    elif cmd in ("cover", "uncover"):
        api("XMoveWindow", I, U, I, I)(other,30 if cmd=="cover" else 300,30)
        api("XRaiseWindow", I, U)(other)
    elif cmd == "close":
        api("XDestroyWindow", I, U)(chosen)
    else:
        raise ValueError
api("XCloseDisplay", I)()
"""


def line(child, timeout=10):
    check(select.select([child.stdout], [], [], timeout)[0], "Private test child timed out.")
    result = child.stdout.readline()
    check(result, "Private test child ended unexpectedly.")
    return result.strip()


def ask(child, data):
    child.stdin.write(data + b"\n")
    child.stdin.flush()
    return line(child)


@contextmanager
def process(*cmd, **params):
    child = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **params
    )
    try:
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def receive(base, url, *, expected=200, method="GET", headers=None):
    check(ADDRESS.fullmatch(base) and (url == base or url.startswith(base + "/")), "Nonlocal request.")
    with closing(HTTPConnection("127.0.0.1", urlsplit(base).port, timeout=10)) as client:
        client.request(method, urlsplit(url).path, headers=headers or {})
        response = client.getresponse()
        data = response.read()
        check(response.status == expected, f"Expected HTTP {expected}, received {response.status}")
        if expected == 200:
            check("no-store" in response.getheader("Cache-Control", ""), "Missing cache protection.")
        if data.startswith(b"\xff\xd8"):
            check(response.getheader("Content-Type") == "image/jpeg", "Unexpected image type.")
        return data


def controls(entry):
    names = {
        name.decode(): url.decode() for url, name in re.findall(rb'<a href="([^"]+)">([^<]+)</a>', entry)
    }
    guide = entry.partition(b"<h2>VIEW</h2>")[0]
    check(
        all(label in guide for label in (b"SCREEN NOW", b"FRAME CHECK", b"NEXT FRAME", b"CAPTURED_AT")),
        "Missing live capture instructions.",
    )
    check(
        b"ACCESS READ ONLY" in entry and b"Fjord board" not in entry and b"Other board" not in entry,
        "Scope error.",
    )
    return tuple(names[name] for name in ("SCREEN NOW", "FRAME CHECK", "NEXT FRAME"))


def check_status(entry, report, marker):
    pair = re.search(rb"LIVE SCREEN [^\n]* frame ([A-Za-z0-9_-]{8})", entry)
    check(pair and "FRAME CHECK · ".encode() + pair[1] in report, "Wrong frame ID.")
    check(marker in report and b"CAPTURED_AT " in report, "Missing or incorrect capture status.")


def pixels(jpeg, kind, color, *, two_windows=True):
    from PIL import Image

    with Image.open(io.BytesIO(jpeg), formats=["JPEG"]) as image:
        check(
            image.size == ((200, 120) if kind == "window" else (1280, 960)), "Unexpected capture dimensions."
        )

        def same(sample, expected):
            return all(abs(a - b) <= 6 for a, b in zip(sample, expected))

        expected = {"red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255)}[color]
        check(same(image.getpixel((90, 75)), expected), "Wrong capture color.")
        if kind == "window":
            check(
                all(same(bound, expected) for bound in zip(*image.getextrema())),
                "Foreign pixels in selected window.",
            )
        elif two_windows and color != "green":
            check(
                same(image.getpixel((370, 75)), (0, 255, 0)), "Missing second test window in display image."
            )


def exercise(owner, client):
    def call(action, *, ok=True, **payload):
        reply = json.loads(ask(owner, json.dumps(dict(action=action, payload=payload)).encode()))
        check(reply.get("ok") is ok, f"Unexpected owner response for {action}.")
        return reply.get("result")

    def paint(command):
        check(ask(client, command.encode()) == b"ready", "Synthetic drawing failed.")

    state = call("state")
    check(state["relay"] == "local" and not state["session"], "Expected loopback-only preferences.")
    for kind in ("display", "window"):
        paint("uncover")
        paint("red")
        options = call("screens", kind=kind)
        if kind == "display":
            (target,) = options
        else:
            check(
                len(options) == 2 and any("Other board" in item["label"] for item in options),
                "Unexpected X11 window list.",
            )
            (target,) = (item for item in options if "Fjord board" in item["label"])
        check(target["kind"] == kind and target["live"], "Not a live source.")
        key = target["id"]
        call("start", screen=key, ttl=300, ok=False)
        preview = call("screen_preview", id=key)["image"]
        pixels(base64.b64decode(preview.split(",", 1)[1], validate=True), kind, "red")
        session = call("start", screen=key, ttl=300)
        base = session["url"]
        check(session["liveScreen"] and not session["write"], "Unexpected share permission.")
        entry = receive(base, base)
        now, report, later = controls(entry)
        receive(base, now, method="HEAD", expected=204)
        receive(base, now, headers={"Purpose": "preview"}, expected=204)
        check(b"No capture verified" in receive(base, report), "Automatic preview captured an image.")
        paint("blue")
        first = receive(base, now)
        pixels(first, kind, "blue")
        check_status(entry, receive(base, report), b"First capture")
        old = (now, report, later)
        for action, color, changed in (
            ("red", "red", True),
            ("cover", "red" if kind == "window" else "green", kind != "window"),
        ):
            entry = receive(base, later)
            new = controls(entry)
            check(len(set(new + (now, report, later))) == 6, "Reused frame addresses.")
            now, report, later = new
            check(b"No capture verified" in receive(base, report), "Old status on a fresh pair.")
            paint(action)
            pixels(receive(base, now), kind, color)
            status = receive(base, report)
            marker = b"Image bytes changed" if changed else b"Same image bytes"
            check_status(entry, status, marker)
        check(b"First capture" in receive(base, old[1]), "Earlier check was overwritten.")
        if kind == "window":
            paint("close")
            receive(base, now, expected=404)
            receive(base, now, expected=404)
            check(b"No capture verified" in receive(base, report), "Failed window retained a success marker.")
        call("stop")
        for url in (base, *old, now, report, later):
            receive(base, url, expected=404)
        call("start", screen=key, ttl=300, ok=False)
        print(
            "PASS",
            kind,
            "preview, live JPEG, fresh and covered frames, checks, stop and stale ID",
            flush=True,
        )


def native_ui(root):
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib

    def walk(node):
        yield node
        for i in range(node.get_child_count()):
            child = node.get_child_at_index(i)
            if child:
                yield from walk(child)

    def control(name, role="push button"):
        def find():
            try:
                for node in walk(Atspi.get_desktop(0)):
                    if node.get_role_name() == role and node.get_name() == name:
                        # The workspace can also expose a disabled start button
                        # while the selected source's preview is still loading.
                        if role == "push button" and not node.get_state_set().contains(
                            Atspi.StateType.SENSITIVE
                        ):
                            continue
                        pos = node.get_extents(Atspi.CoordType.SCREEN)
                        if pos.x >= 0 and pos.y >= 0 and pos.width and pos.height:
                            return pos
            except GLib.Error:
                pass

        return wait_for(find, "Missing control: " + name)

    def click(name):
        pos = control(name)
        x("mousemove", pos.x + pos.width // 2, pos.y + pos.height // 2, "click", 1)

    with window_manager():
        with process("python3", "-B", "-u", "-c", CLIENT, "single") as client:
            check(line(client) == b"ready", "Missing test window.")
            with process(root / "root/usr/bin/pcp-desktop", cwd=root / "Home") as app:
                control("Computer use")
                x("search", "--name", "^Fjord board$", "windowmove", "5", "5")
                for kind in ("window", "display"):
                    check(ask(client, b"red") == b"ready", "Redraw failed.")
                    previous = clipboard()
                    click("Computer use")
                    if kind == "window":
                        control("Skip tour")
                        x("key", "Escape")
                    click("Screen sharing")
                    if kind == "window":
                        # The second visit should go directly to the controls.
                        control("Skip tour")
                        x("key", "Escape")
                    click(kind.capitalize())
                    control("Choose a " + kind, "combo box")
                    x("key", "Down")
                    click("Start & copy prompt")
                    prompt, base = copied_prompt(previous)
                    check(kind in prompt, "Wrong sharing scope on the clipboard")
                    now, report, later = controls(receive(base, base))
                    pixels(receive(base, now), kind, "red", two_windows=False)
                    check(b"First capture" in receive(base, report), "Missing initial frame.")
                    check(ask(client, b"blue") == b"ready", "Redraw failed.")
                    next_image, next_report, _ = controls(receive(base, later))
                    pixels(receive(base, next_image), kind, "blue", two_windows=False)
                    check(b"Image bytes changed" in receive(base, next_report), "Missing frame update.")
                    previous = clipboard()
                    click("Copy fresh view")
                    prompt, fresh = copied_prompt(previous, fresh=True)
                    check("current" in prompt and kind in prompt, "Expected the current screen or window")
                    check(fresh.startswith(base + "/s/"), "Unexpected fresh reader scope.")
                    fresh_image, _, _ = controls(receive(base, fresh))
                    pixels(receive(base, fresh_image), kind, "blue", two_windows=False)
                    click("Stop sharing")
                    control("Computer use")
                    for address in (base, now, later, next_image, fresh, fresh_image):
                        receive(base, address, expected=404)
                    print("PASS native UI", kind, "preview, immediate prompt, refresh and stop", flush=True)
                x("key", "alt+F4")
                check(app.wait(timeout=10) == 0, "UI shutdown failed.")


def inside():
    root = Path.cwd()
    check(
        root.parent == Path("/tmp") and root.name.startswith("freebotter-capture-"),
        "Missing disposable root.",
    )
    check(not os.getenv("DISPLAY") and not os.getenv("WAYLAND_DISPLAY"), "Inherited display refused.")
    check(
        os.environ["DBUS_SESSION_BUS_ADDRESS"].startswith("unix:path=" + str(root) + "/"),
        "Missing private D-Bus.",
    )
    check(
        os.environ["HOME"] == str(root / "Home")
        and (root / "data/cx.pcp.desktop/relay.txt").read_text() == "local",
        "Unexpected profile.",
    )
    authority = root / "private.auth"
    authority.touch(mode=0o600)
    cookie = secrets.token_hex(16)
    os.environ["XAUTHORITY"] = str(authority)

    def authorize(display):
        subprocess.run(["xauth", "-n", "add", display, ".", cookie], check=True)

    # Xvfb reads the cookie on startup. Add the actual display number only after
    # the private server selects it. xauth writes only our temporary authority file.
    authorize(":65535")
    with process(
        "Xvfb",
        "-displayfd",
        "1",
        "-screen",
        "0",
        "1280x960x24",
        "-noreset",
        "-nolisten",
        "tcp",
        "-auth",
        authority,
        "+extension",
        "Composite",
    ) as server:
        number = line(server)
        check(number.isdigit() and server.poll() is None, "Could not start private Xvfb.")
        os.environ["DISPLAY"] = ":" + number.decode()
        authorize(os.environ["DISPLAY"])
        with process("python3", "-B", "-u", "-c", CLIENT) as client:
            check(line(client) == b"ready", "Synthetic scene did not open.")
            env = {**os.environ, "PCP_DESKTOP_DATA_DIR": str(root / "data/cx.pcp.desktop")}
            with process(root / "root/usr/bin/pcp-owner", env=env) as owner:
                exercise(owner, client)
                owner.stdin.close()
                check(owner.wait(timeout=10) == 0, "Owner shutdown failed.")
            client.stdin.write(b"done\n")
            client.stdin.flush()
            check(client.wait(timeout=3) == 0 and server.poll() is None, "Display changed during test.")
        native_ui(root)
        check(server.poll() is None, "Lost Xvfb during the UI test.")


def test(package):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    from linux_smoke import Trial

    with package.open("rb") as stream:
        print("SHA256", hashlib.file_digest(stream, "sha256").hexdigest(), flush=True)
    with tempfile.TemporaryDirectory(prefix="freebotter-capture-", dir="/tmp") as work:
        root = Path(work)
        trial = Trial(root)
        home = root / "Home"
        home.mkdir()
        trial.env.update(HOME=str(home), XDG_SESSION_TYPE="x11")
        trial.install(package.resolve(strict=True))
        trial.launch("accept")
        trial.env.update(GTK_USE_PORTAL="0", GTK_A11Y="1", GTK_MODULES="atk-bridge")
        trial.env.pop("NO_AT_BRIDGE")
        (root / "services").mkdir()
        shutil.copyfile(
            "/usr/share/dbus-1/services/org.a11y.Bus.service", root / "services/org.a11y.Bus.service"
        )
        (root / "bus.conf").write_text(f"""<busconfig>
          <type>session</type><listen>unix:tmpdir={work}</listen><auth>EXTERNAL</auth>
          <servicedir>{work}/services</servicedir>
          <policy context="default"><allow send_destination="*"/><allow own="*"/><allow receive_sender="*"/></policy>
        </busconfig>""")
        print(
            trial.run(
                "dbus-run-session",
                "--config-file=" + str(root / "bus.conf"),
                "--",
                "python3",
                "-B",
                Path(__file__).resolve(),
                "--inside",
            )
        )
        trial.dpkg("--purge", "freebotter")


if __name__ == "__main__":
    check(os.geteuid() != 0, "Run this as an ordinary user.")
    if sys.argv[1:] == ["--inside"]:
        inside()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("package", type=Path)
        test(parser.parse_args().package)
