"""Install, launch, upgrade and purge trusted Freebotter DEBs in disposable dpkg roots.

Run as an ordinary Ubuntu 24.04 amd64 user with the package dependencies,
desktop-file-utils, xvfb, xauth, openbox, xdotool and xclip installed.
    python3 desktop/tools/linux_smoke.py new.deb --upgrade-from previous.deb

Only the package database, installed files, X11 display and profile are isolated.
The app uses the host's runtime libraries. This is not a sandbox for untrusted code.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import signal
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from email.parser import Parser
from pathlib import Path

LICENSE = Path(__file__).resolve().parents[2] / "LICENSE"
DEPENDENCIES = (
    "libc6",
    "libgtk-3-0t64",
    "libayatana-appindicator3-1",
    "libwebkit2gtk-4.1-0",
    "libxcb1",
    "libxcb-composite0",
    "libxcb-res0",
)
# Both keyboard and clipboard are confined to the new, authenticated Xvfb display.
# A visible window alone would miss a blank WebKit view or a failed sidecar.
UI = r"""
# If a GTK client maps its first window as Openbox takes control of the
# fresh display, the window may stay unmapped. Wait for Openbox's own signal.
marker="$XDG_RUNTIME_DIR/.window-manager-$$"
openbox --startup "touch '$marker'" >/dev/null 2>&1 & wm=$!
trap 'kill "$wm" 2>/dev/null || true' EXIT
until [[ -f $marker ]]; do
    kill -0 "$wm"
    if (( SECONDS > 8 )); then echo 'Window manager did not start.' >&2; exit 1; fi
    sleep .05
done
rm -f -- "$marker"
./root/usr/bin/pcp-desktop & app=$!
trap 'kill "$wm" "$app" 2>/dev/null || true' EXIT
pressed=no
skipped=no
ready=no
observed=no
state=no-window
# The native owner may take 30 seconds to answer the first request. The
# number of clipboard polls depends on the window manager and CPU load.
deadline=$((SECONDS+37))
while ((SECONDS < deadline)); do
    kill -0 "$app"
    win=$(xdotool search --all --onlyvisible --pid "$app" --name '^Freebotter$' | head -n1)
    if [ -n "$win" ]; then
        xdotool windowactivate --sync "$win"
        xdotool key --clearmodifiers ctrl+a ctrl+c
        text=$(timeout 1 xclip -selection clipboard -o 2>/dev/null || true)
        state=window
        if [[ $text == *"Startup failed"* || $text == *"The local service is unavailable."* ]]; then
            echo "Native startup failed at $1." >&2; exit 1
        fi
        if [[ $text == *"Starting…"* ]]; then state=starting; fi
        if [[ $text == *"Free software. Yours to keep."* ]]; then
            state=license
            [[ $text == *"MIT License"* &&
               $text == *"I acknowledge and accept the free provision of this software and its license terms."* &&
               $text == *"Accept & Continue"* ]] || { echo 'Missing license confirmation text.' >&2; exit 1; }
            case "$1" in
                dismiss)
                    # Enter with an unchecked box must leave the notice open.
                    if [[ $pressed == yes ]]; then observed=yes; break; fi
                    xdotool key --clearmodifiers Return
                    pressed=yes ;;
                accept)
                    if [[ $pressed == no ]]; then
                        xdotool key --clearmodifiers space
                        sleep .2
                        xdotool key --clearmodifiers Return
                        pressed=yes
                    fi ;;
                restart) echo 'The license notice appeared again after acceptance.' >&2; exit 1 ;;
            esac
        elif [[ $text == *"Skip tour"* ]]; then
            state=tour
            # The workspace can be visible underneath its first-run tour.
            # Check this branch first and dismiss without activating any action.
            if [[ $1 != accept || $pressed != yes ]]; then
                echo "Unexpected workspace tour at $1." >&2; exit 1
            fi
            if [[ $skipped == no ]]; then
                xdotool key --clearmodifiers Escape
                skipped=yes
            fi
        elif [[ $text == *Ready* && $text == *"Memory"* && $text == *FileShare* &&
                $text == *"This link works on this computer only."* &&
                $text == *"Read & write"* && $text == *"Share memory"* &&
                $text != *"Memory sharing is on"* ]]; then
            if [[ $1 == dismiss ]]; then echo 'The unchecked license was accepted.' >&2; exit 1; fi
            if [[ $1 == accept && $skipped == no ]]; then
                state=waiting-for-tour
            elif [[ $ready == yes ]]; then
                observed=yes; break
            else
                ready=yes
            fi
        fi
    fi
    sleep .25
done
if [[ $observed != yes ]]; then
    echo "Missing expected license or read-only UI at $1 (last state $state)." >&2; exit 1
fi
xdotool key --clearmodifiers alt+F4
wait "$app"
"""


def require(ok, message):
    if not ok:
        raise SystemExit(message)


class Trial:
    def __init__(self, work):
        self.work = work
        self.root = work / "root"
        self.admin = self.root / "var/lib/dpkg"
        self.data = work / "data/cx.pcp.desktop"
        self.env = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(work),
            "TMPDIR": str(work),
            "XDG_DATA_HOME": str(work / "data"),
            "XDG_CONFIG_HOME": str(work / "config"),
            "XDG_CACHE_HOME": str(work / "cache"),
            "XDG_RUNTIME_DIR": str(work),
            "LANG": "C.UTF-8",
            "LANGUAGE": "en_US",
            "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=" + str(work / "no-system-bus"),
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + str(work / "no-session-bus"),
            "GSETTINGS_BACKEND": "memory",
            "GIO_USE_VFS": "local",
            "GDK_BACKEND": "x11",
            "LIBGL_ALWAYS_SOFTWARE": "1",
            "WEBKIT_DISABLE_DMABUF_RENDERER": "1",
            "NO_AT_BRIDGE": "1",
        }
        # Import only the dependency records, so dpkg really checks the package's Depends field.
        for name in ("updates", "parts", "triggers", "info"):
            (self.admin / name).mkdir(parents=True)
        with (self.admin / "status").open("w") as out:
            for dep in DEPENDENCIES:
                record = self.run("dpkg-query", "-s", dep + ":amd64")
                require("Status: install ok installed" in record, "Missing dependency: " + dep)
                out.write(record.strip() + "\n\n")
                suffix = ":amd64" if "Multi-Arch: same" in record.splitlines() else ""
                (self.admin / "info" / (dep + suffix + ".list")).write_text("/.\n")
        self.data.mkdir(parents=True)
        (self.data / "relay.txt").write_text("local")

    def run(self, *command, input=None, env=None):
        with subprocess.Popen(
            command,
            cwd=self.work,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=self.env | (env or {}),
            text=True,
            start_new_session=True,
        ) as process:
            try:
                output, _ = process.communicate(input, timeout=60 if command[0] == "xvfb-run" else 45)
            except BaseException:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                raise
        if process.returncode:
            # xvfb-run merges stderr into its captured stdout. Surface only
            # expected diagnostic lines, never clipboard data or link text.
            if command[0] == "xvfb-run":
                for line in output.splitlines():
                    if line.startswith(
                        (
                            "Missing expected license",
                            "Native startup failed",
                            "Window manager did not start.",
                            "The license notice",
                            "The unchecked license",
                            "Missing license confirmation",
                            "Unexpected sample onboarding",
                        )
                    ):
                        print(line, flush=True)
            raise SystemExit(f"{command[0]} failed with status {process.returncode}.")
        return output

    def dpkg(self, *args):
        return self.run(
            "dpkg",
            "--root=" + str(self.root),
            "--admindir=" + str(self.admin),
            "--log=" + str(self.work / "dpkg.log"),
            "--no-triggers",
            "--force-not-root",
            *args,
        )

    def install(self, package, expected_version=None):
        fields = Parser().parsestr(self.run("dpkg-deb", "--field", package))
        version = fields["Version"]
        require(fields["Package"] == "freebotter" and fields["Architecture"] == "amd64", "Unexpected DEB.")
        if expected_version:
            require(version == expected_version, "Wrong release version.")
            require("libc6 (>= 2.38)" in fields["Depends"], "Missing glibc dependency.")
        print(f"Installing Freebotter {version}", flush=True)
        self.dpkg("--install", package)
        status = self.run("dpkg-query", "--admindir=" + str(self.admin), "-s", "freebotter")
        require(
            "Status: install ok installed" in status and f"Version: {version}\n" in status, "Not installed."
        )
        require(not self.dpkg("--verify", "freebotter"), "Installed files differ from package.")
        launcher = self.root / "usr/share/applications/Freebotter.desktop"
        self.run("desktop-file-validate", launcher)
        require("Exec=pcp-desktop" in launcher.read_text().splitlines(), "Wrong launcher.")
        if expected_version:
            model = self.root / "usr/lib/Freebotter/blink.q4"
            require(
                model.is_file()
                and not model.is_symlink()
                and model.read_bytes() == (LICENSE.parent / "desktop/models/blink.q4").read_bytes(),
                "Incorrect multilingual memory table.",
            )
            require(
                (self.root / "usr/lib/Freebotter/Memory-Model-LICENSE.txt").read_bytes()
                == (LICENSE.parent / "desktop/legal/memory-model.txt").read_bytes(),
                "Missing memory model license.",
            )
            for name in ("usr/share/doc/freebotter/copyright", "usr/lib/Freebotter/LICENSE.txt"):
                installed = self.root / name
                require(
                    installed.is_file()
                    and not installed.is_symlink()
                    and installed.read_bytes() == LICENSE.read_bytes(),
                    f"Missing or mismatched MIT license in /{name}.",
                )
        return version

    def owner(self, *calls):
        text = "".join(json.dumps(dict(action=a, payload=p)) + "\n" for a, p in calls)
        output = self.run(
            self.root / "usr/bin/pcp-owner", input=text, env={"PCP_DESKTOP_DATA_DIR": str(self.data)}
        )
        results = [json.loads(row) for row in output.splitlines()]
        require(len(results) == len(calls) and all(r.get("ok") for r in results), "Owner command failed.")
        return [r["result"] for r in results]

    def seed(self):
        fresh, _, project, _ = self.owner(
            ("state", {}),
            ("add_memory", {"text": "Test – 437 €"}),
            ("create_project", {"name": "Fjord"}),
            ("add_memory", {"text": "Project only"}),
        )
        require(
            not fresh["memories"] and not fresh["projects"] and fresh["relay"] == "local", "Not isolated."
        )
        return project

    def launch(self, mode):
        self.run("xvfb-run", "-a", "-s", "-screen 0 1280x960x24 -nolisten tcp", "bash", "-ec", UI, "ui", mode)
        (state,) = self.owner(("state", {}))
        require(
            state["safety_acknowledged"] is (mode != "dismiss"), f"Unexpected acknowledgment after {mode}."
        )
        require(state["session"] is None and state["relay"] == "local", "Unexpected sharing state.")
        uri = (self.data / "desktop.db").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            records = db.execute("SELECT version, accepted_at FROM desktop_acceptance").fetchall()
        print(f"Native UI {mode} OK", flush=True)
        return records

    def exercise(self, previous, package, expected_version):
        if previous:
            before = self.install(previous)
            self.run("dpkg", "--compare-versions", before, "lt", expected_version)
            project = self.seed()
        self.install(package, expected_version)
        # Closing the window is not consent. The second launch must still show the notice.
        require(not self.launch("dismiss"), "Closing an unchecked notice recorded acceptance.")
        started = datetime.now(timezone.utc).replace(microsecond=0)
        records = self.launch("accept")
        require(len(records) == 1 and records[0][0] == expected_version, "Wrong accepted version.")
        stamp = datetime.fromisoformat(records[0][1])
        require(
            stamp.tzinfo == timezone.utc
            and stamp.isoformat(timespec="seconds") == records[0][1]
            and started <= stamp <= datetime.now(timezone.utc),
            "Expected a UTC timestamp from this acceptance.",
        )
        print(f"One local acceptance of {expected_version} recorded in UTC.", flush=True)
        if not previous:
            project = self.seed()
        require(self.launch("restart") == records, "Restart changed the acceptance record.")
        workspace, _, active = self.owner(
            ("state", {}),
            ("select_project", {"id": project["id"]}),
            ("state", {}),
        )
        require(
            workspace["projects"] == [project]
            and workspace["project"] is None
            and workspace["memories"] == [{"id": "1", "text": "Test – 437 €"}]
            and active["memories"] == [{"id": "1", "text": "Project only"}]
            and workspace["session"] is None
            and active["session"] is None,
            "Unexpected workspace contents after restart.",
        )
        self.dpkg("--purge", "freebotter")
        require(not any(p.is_file() for p in (self.root / "usr").rglob("*")), "Package files left behind.")
        require((self.data / "desktop.db").is_file(), "Purge removed the user's database.")
        print(
            "Upgrade" if previous else "Clean install",
            "OK · MIT licenses, first launch, acknowledgment, private restart, persistent memories and purge",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--upgrade-from", type=Path)
    config = Path(__file__).resolve().parents[1] / "src-tauri/tauri.conf.json"
    parser.add_argument("--version", default=json.loads(config.read_text())["version"])
    args = parser.parse_args()
    os_info = platform.freedesktop_os_release()
    require(os.geteuid() != 0, "Run this check as an ordinary user.")
    require(
        os_info["ID"] == "ubuntu" and os_info["VERSION_ID"] == "24.04" and platform.machine() == "x86_64",
        "Use Ubuntu 24.04 amd64.",
    )
    package = args.package.resolve(strict=True)
    with package.open("rb") as stream:
        print("SHA256", hashlib.file_digest(stream, "sha256").hexdigest())
    trials = [None]
    if args.upgrade_from:
        trials.append(args.upgrade_from.resolve(strict=True))
    for previous in trials:
        with tempfile.TemporaryDirectory(prefix="freebotter-smoke-", dir="/tmp") as work:
            Trial(Path(work)).exercise(previous, package, args.version)


if __name__ == "__main__":
    main()
