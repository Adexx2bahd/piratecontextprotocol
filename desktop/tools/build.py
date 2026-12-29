"""Build and smoke-test the native host's private sidecar, then bundle with Tauri."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager, closing
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

TOOLS = Path(__file__).resolve().parent
PROJECT = TOOLS.parent
ROOT = PROJECT.parent
TAURI = PROJECT / "src-tauri"
WORK = TAURI / "target" / "owner-build"
CLI = "@tauri-apps/cli@2.13.1"
BUNDLES = {"Linux": "deb", "Darwin": "app", "Windows": "nsis"}


def desktop_config():
    return json.loads((TAURI / "tauri.conf.json").read_text(encoding="utf-8"))


def windows_resources():
    """Keep the Windows helper's Explorer metadata in sync with the installer."""
    config = desktop_config()
    version = config["version"]
    parts = (*map(int, version.split(".")), 0)
    if len(parts) != 4 or any(n < 0 or n > 65535 for n in parts):
        raise SystemExit("Expected a numeric three-part desktop version.")
    strings = {
        "CompanyName": config["bundle"]["publisher"],
        "FileDescription": "Freebotter local service",
        "FileVersion": version,
        "InternalName": "pcp-owner",
        "LegalCopyright": config["bundle"]["copyright"],
        "OriginalFilename": "pcp-owner.exe",
        "ProductName": config["productName"],
        "ProductVersion": version,
    }
    values = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in strings.items())
    path = WORK / "windows-version.txt"
    path.write_text(
        f"VSVersionInfo(ffi=FixedFileInfo(filevers={parts}, prodvers={parts}, "
        "mask=0x3f, flags=0x0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)), "
        f"kids=[StringFileInfo([StringTable('040904b0', [{values}])]), "
        "VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n",
        encoding="utf-8",
    )
    return ["--icon", TAURI / "icons/icon.ico", "--version-file", path]


def owner_name():
    info = subprocess.check_output(["rustc", "-vV"], text=True)
    target = next(line.split(": ")[1] for line in info.splitlines() if line.startswith("host: "))
    machine = "aarch64" if platform.machine().lower() in {"arm64", "aarch64"} else platform.machine().lower()
    if not target.startswith(("x86_64" if machine == "amd64" else machine) + "-"):
        raise SystemExit("Use Python and Rust built for the same host architecture.")
    return "pcp-owner-" + target


def freeze(owner):
    WORK.mkdir(exist_ok=True, parents=True)
    # A signed one-file distribution also needs the same identity inside the Python archive.
    identity = os.getenv("APPLE_SIGNING_IDENTITY") if sys.platform == "darwin" else None
    sign = ["--codesign-identity", identity] if identity and identity != "-" else []
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--onefile",
            "--console",
            "--noupx",
            "--name",
            owner,
            "--paths",
            str(ROOT / "src"),
            "--specpath",
            str(WORK),
            "--workpath",
            str(WORK),
            "--distpath",
            str(TAURI / "binaries"),
            "--collect-data",
            "pcp",
            "--collect-data",
            "certifi",
            "--collect-submodules",
            "mss",
            "--hidden-import",
            "uvicorn.protocols.http.h11_impl",
            "--hidden-import",
            "uvicorn.lifespan.off",
            "--hidden-import",
            "uvicorn.loops.asyncio",
            *(windows_resources() if os.name == "nt" else []),
            *sign,
            str(TOOLS / "owner_entry.py"),
        ],
        cwd=WORK,
        check=True,
    )


@asynccontextmanager
async def run_owner(executable, folder):
    process = await asyncio.create_subprocess_exec(
        executable,
        cwd=folder,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, "PCP_DESKTOP_DATA_DIR": str(folder / "workspace")},
    )

    async def command(action, **payload):
        frame = json.dumps(dict(action=action, payload=payload), ensure_ascii=False)
        process.stdin.write(frame.encode() + b"\n")
        await process.stdin.drain()
        reply = json.loads(await process.stdout.readline())
        if reply.get("ok") is not True:
            raise SystemExit(f"Packaged service failed the {action} check.")
        return reply["result"]

    try:
        async with asyncio.timeout(60):
            yield command
    finally:
        process.stdin.close()
        try:
            code = await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise SystemExit("Packaged service did not stop on EOF.") from None
        if code:
            raise SystemExit(f"Packaged service exited with status {code}.")


def open_link(page, label):
    row = re.search(r"OPEN ([0-9]+) │ " + re.escape(label), page)
    match = row and re.search(r'<a href="([^"]+)">OPEN ' + row[1] + r"</a>", page)
    if not match:
        raise SystemExit("Packaged service omitted a navigation control.")
    return match[1]


def local_reader(entry):
    """No proxies, redirects or requests outside this sidecar's loopback listener."""
    origin = urlsplit(entry)
    if origin.scheme != "http" or origin.hostname != "127.0.0.1" or not origin.port:
        raise SystemExit("Expected a loopback share.")

    def get(url, status=200):
        target = urlsplit(url)
        if target.scheme != origin.scheme or target.netloc != origin.netloc:
            raise SystemExit("Unexpected navigation outside the local share.")
        with closing(HTTPConnection("127.0.0.1", origin.port, timeout=5)) as client:
            client.request("GET", target.path, headers={"Accept": "text/html"})
            response = client.getresponse()
            if response.status != status:
                raise SystemExit(f"Unexpected local share HTTP status {response.status}.")
            return response.read()

    return get


async def check_selection(executable, folder):
    source = folder / "Überblick 路.md"
    original = "Geprüfte Kopie · vor Änderung"
    replacement = "Unshared edit"
    source.write_bytes(original.encode())
    temp = folder / "Vorläufig.txt"
    temp.write_bytes(b"Unshared data")
    sample = "Fjord\nBeschluss · 437 €"
    async with run_owner(executable, folder) as call:
        if (await call("state"))["memories"]:
            raise SystemExit("Expected an empty, isolated desktop workspace.")
        await call("set_relay", relay="local")
        note = await call("add_memory", text=sample)
        selected = await call("select_files", paths=[str(temp)])
        uploaded = await call("add_uploads", paths=[str(source)])
        if selected[0]["name"] != temp.name or uploaded[0]["name"] != source.name:
            raise SystemExit("Unicode path did not survive the owner round trip.")

    source.write_bytes(replacement.encode())
    async with run_owner(executable, folder) as call:
        snapshot = await call("state")
        if (
            snapshot["relay"] != "local"
            or snapshot["session"] is not None
            or snapshot["files"]
            or snapshot["memories"] != [{"id": note, "text": sample}]
            or snapshot["uploads"] != uploaded
        ):
            raise SystemExit("Unexpected owner state after restart.")
        share = await call("start", memories=[note], files=[uploaded[0]["id"]], ttl=300)
        get = local_reader(share["url"])
        root = get(share["url"]).decode()
        directory = get(open_link(root, "FILES")).decode()
        page = get(open_link(directory, "FILE " + source.name)).decode()
        download = open_link(page, "DOWNLOAD")
        if (
            sample not in root
            or temp.name in directory
            or original not in page
            or replacement in page
            or get(download) != original.encode()
        ):
            raise SystemExit("Reviewed selection changed after the original file was edited.")
        await call("stop")
        get(share["url"], 404)
        get(download, 404)
        travel = await call("add_memory", text="Travel expenses and taxi receipts")
        await call("add_memory", text="Coffee beans for the kitchen")
        hits = await call("find_memories", project_id=None, query="Reisekosten")
        if not hits or hits[0]["id"] != travel or hits[0]["reason"] != "similar meaning":
            raise SystemExit("Packaged multilingual memory lookup failed.")
        project = await call("create_project", name="Fjord")
        key = project["id"]
        private_note = await call("add_memory", text="Fjord project only")
        copies = await call("project_drop", project_id=key, paths=[str(source)])

    async with run_owner(executable, folder) as call:
        initial = await call("state")
        if initial["project"] or initial["uploads"] != uploaded or initial["projects"] != [project]:
            raise SystemExit("Project material leaked into the default workspace after restart.")
        await call("select_project", id=key)
        snapshot = await call("state")
        if snapshot["uploads"] != copies or snapshot["memories"] != [
            {"id": private_note, "text": "Fjord project only"}
        ]:
            raise SystemExit("Cannot reopen the selected project's copies and notes.")
        share = await call("start", memories=[private_note], files=[copies[0]["id"]], project_id=key, ttl=300)
        get = local_reader(share["url"])
        root = get(share["url"]).decode()
        directory = get(open_link(root, "FILES")).decode()
        page = get(open_link(directory, "FILE " + source.name)).decode()
        if "PROJECT · Fjord" not in root or "Fjord project only" not in root or sample in root:
            raise SystemExit("Unexpected project scope in the reader.")
        if get(open_link(page, "DOWNLOAD")) != replacement.encode():
            raise SystemExit("Same-name copies must be isolated between workspaces.")
        await call("stop")
        get(share["url"], 404)


def smoke(executable):
    """Run the packaged binary with synthetic state and private loopback shares."""
    with tempfile.TemporaryDirectory(dir=WORK) as tmp:
        asyncio.run(check_selection(executable, Path(tmp).resolve()))
    print("Sidecar OK · Unicode, restart, isolated projects, upload bytes and revocation", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sidecar-only", action="store_true", help="Prepare the sidecar for Cargo tests")
    parser.add_argument(
        "--no-bundle", action="store_true", help="Build a runnable local pair without an installer"
    )
    parser.add_argument(
        "--app-only", action="store_true", help="Build the macOS app and leave disk image creation for later"
    )
    args = parser.parse_args()
    if args.app_only and (sys.platform != "darwin" or args.no_bundle or args.sidecar_only):
        parser.error("--app-only requires a bundled macOS build")
    name = owner_name()
    freeze(name)
    # Keep the development sidecar's loose resources in its private build
    # directory. Tauri installs the original checked-in table separately.
    shutil.copyfile(PROJECT / "models/blink.q4", TAURI / "binaries/blink.q4")
    smoke(TAURI / "binaries" / (name + (".exe" if os.name == "nt" else "")))
    if args.sidecar_only:
        return
    npx = shutil.which("npx")
    if npx is None:
        raise SystemExit("Install Node.js with npm for the Tauri CLI.")
    opts = ["--no-bundle"] if args.no_bundle else ["--bundles", BUNDLES[platform.system()]]
    if sys.platform == "darwin" and os.getenv("APPLE_SIGNING_IDENTITY", "-") == "-":
        # Local test builds have no Apple team ID for the embedded interpreter and extensions.
        dev_signing = {"signingIdentity": "-", "hardenedRuntime": False}
        opts.extend(["--config", json.dumps({"bundle": {"macOS": dev_signing}})])
    # Notarization transmits a complete build to Apple. Only macos_release.py
    # performs this step, on an explicit request for the final distribution image.
    env = os.environ.copy()
    if sys.platform == "darwin":
        for key in ("APPLE_ID", "APPLE_PASSWORD", "APPLE_API_KEY", "APPLE_API_KEY_PATH", "APPLE_API_ISSUER"):
            env.pop(key, None)
    subprocess.run(
        [npx, "--yes", CLI, "build", "--ci", *opts, "--", "--locked"],
        cwd=PROJECT,
        env=env,
        check=True,
    )
    if sys.platform == "darwin" and not args.no_bundle:
        app = TAURI / "target/release/bundle/macos/Freebotter.app"
        if (app / "Contents/Resources/LICENSE.txt").read_bytes() != (ROOT / "LICENSE").read_bytes():
            raise SystemExit("Incorrect MIT License in the app bundle.")
        subprocess.run(["codesign", "--verify", "--strict", "--deep", app], check=True)
        smoke(app / "Contents/MacOS/pcp-owner")
        if int(platform.mac_ver()[0].split(".")[0]) >= 14:
            subprocess.run(
                [
                    sys.executable,
                    TOOLS / "macos_screen_smoke.py",
                    "--owner",
                    app / "Contents/MacOS/pcp-owner",
                ],
                check=True,
            )
        if not args.app_only:
            config = desktop_config()
            name = f"Freebotter-{config['version']}-{platform.machine()}-test.dmg"
            target = app.parent.parent / "dmg" / name
            # A local signing identity by itself does not make this a notarized build.
            with tempfile.TemporaryDirectory(dir=WORK) as tmp:
                image = Path(tmp) / name
                subprocess.run(
                    [sys.executable, TOOLS / "macos_dmg.py", "--app", app, "--output", image], check=True
                )
                target.parent.mkdir(exist_ok=True)
                image.replace(target)
            print(f"Test installer (not notarized): {target}", flush=True)


if __name__ == "__main__":
    main()
