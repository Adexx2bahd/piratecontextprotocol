"""Check the local release archives before distribution. No network access."""

import argparse
import hashlib
import posixpath
import re
import subprocess
import tarfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from build_kit import INTERFACE, ROOT, validate_wheel

PRIVATE = {
    ".git",
    ".venv",
    "website",
    "secrets",
    "dist",
    "kit-dist",
    "node_modules",
    "tmp-check",
    "Freebotter-Social-Kit",
    "ovh",
    "private",
    "data",
    "release",
    "__pycache__",
    "pcp-node",
    ".grants",
    ".scratch-grant",
    ".tokens",
    "profile.json",
    "owner.url",
    "peer.cap",
    "mini-spaces.de.md",
}


PRIVATE_SUFFIXES = {
    ".env",
    ".pem",
    ".key",
    ".sqlite",
    ".sqlite3",
    ".log",
    ".pyc",
    ".p8",
    ".p12",
    ".pfx",
    ".keychain",
    ".keychain-db",
    ".mobileprovision",
    ".dmg",
    ".deb",
    ".msi",
    ".exe",
    ".pkg",
}
GENERATED_TAURI_DIRS = {("desktop", "src-tauri", name) for name in ("binaries", "gen", "target")}


def check_paths(paths):
    for name in paths:
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or PRIVATE.intersection(path.parts)
            or any(part.startswith(("pcp-fixture-", "ci-fixtures-", "Freebotter QA ")) for part in path.parts)
            or any(part.endswith((".app", ".apps")) for part in path.parts)
            or path.name.startswith(".env")
            or path.suffix.lower() in PRIVATE_SUFFIXES
            or path.parts[:3] in GENERATED_TAURI_DIRS
            or re.search(r"\.db(?:-|$)", path.name)
        ):
            raise ValueError(f"Unexpected release file: {name}")


def check_docs(files):
    """Check relative Markdown links in the archive's own directory layout."""
    check_paths(files)
    for name, data in files.items():
        if not name.endswith(".md"):
            continue
        text = data.decode()
        links = re.findall(r"\]\(([^)\s]+)\)", text)
        if PurePosixPath(name).name == "README.md":
            links.extend(re.findall(r'<(?:a|img|source)\b[^>]*?\b(?:href|src|srcset)="([^"]+)"', text))
        for href in links:
            link = urlsplit(href)
            if link.scheme or link.netloc or not link.path or link.path.startswith("/"):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(link.path)))
            if target not in files and not any(p.startswith(target + "/") for p in files):
                raise ValueError(f"Broken link in {name}: {href}")


def check(out):
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    base = f"pcp_server-{version}"
    wheel = out / f"{base}-py3-none-any.whl"
    source = out / f"{base}.tar.gz"
    kit = out / f"pcp-application-kit-{INTERFACE}.zip"
    with tarfile.open(source) as archive:
        files = {}
        for member in archive:
            if member.isdir():
                continue
            if not member.isfile() or not member.name.startswith(base + "/"):
                raise ValueError(f"Unexpected source entry: {member.name}")
            files[member.name.removeprefix(base + "/")] = archive.extractfile(member).read()
    check_docs(files)
    for name in (
        "LICENSE",
        "README.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "CHANGELOG.md",
        "Dockerfile",
        ".dockerignore",
        "docs/specification/pcp-0.5-rev4.md",
        "docs/deployment/owner.md",
        "tests/fixtures/rev4/baseline/vectors.json",
        "tools/build_kit.py",
        "desktop/README.md",
        "desktop/models/blink.q4",
        "desktop/legal/memory-model.txt",
        "desktop/legal/relay-terms.txt",
        "desktop/legal/relay-regeln.txt",
        "desktop/src-tauri/Cargo.lock",
        "desktop/src-tauri/tauri.conf.json",
        "desktop/native/PCPSourcePicker.swift",
        "desktop/ui/index.html",
        "docs/freebotter/FileShare-083.png",
        "docs/freebotter/Memory-083.png",
    ):
        if files[name] != (ROOT / name).read_bytes():
            raise ValueError(f"Source mismatch: {name}")
    validate_wheel(wheel)
    with zipfile.ZipFile(wheel) as archive:
        check_paths(archive.namelist())
        sources = {n.removeprefix("src/") for n in files if n.startswith("src/pcp/")}
        packaged = {n for n in archive.namelist() if n.startswith("pcp/")}
        if sources != packaged:
            raise ValueError(f"Wheel and source differ: {sources ^ packaged}")
        for path in packaged:
            if archive.read(path) != files["src/" + path]:
                raise ValueError(f"Wheel contents differ from source: {path}")
        for path in (
            "pcp/cockpit/static/index.html",
            "pcp/cockpit/static/chat.js",
            "pcp/writing/english.txt",
            "pcp/applications/weather/manifest.yaml",
        ):
            if path not in packaged:
                raise ValueError(f"Missing package asset: {path}")
    with zipfile.ZipFile(kit) as archive:
        check_docs({name: archive.read(name) for name in archive.namelist()})
        if archive.read(wheel.name) != wheel.read_bytes():
            raise ValueError("Kit wheel differs from the release wheel")
    for path in (source, wheel, kit):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        print(f"{digest}  {path.name}")


def check_checkout():
    """Check tracked paths even if a file would be omitted from the source distribution."""
    if not (ROOT / ".git").exists():
        raise ValueError("Run --checkout from a Git working tree.")
    listed = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    names = [name.decode() for name in listed.split(b"\0") if name]
    check_paths(names)
    files = {}
    for name in names:
        file = ROOT / name
        if file.is_symlink() or not file.is_file():
            raise ValueError(f"Expected a regular source file: {name}")
        files[name] = file.read_bytes() if name.endswith(".md") else b""
    check_docs(files)
    print(f"Checked {len(files)} tracked paths and local documentation links.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, nargs="?")
    parser.add_argument("--checkout", action="store_true", help="Check tracked source files and README links")
    args = parser.parse_args()
    if not args.checkout and args.out is None:
        parser.error("Provide a release directory or --checkout.")
    if args.checkout:
        check_checkout()
    if args.out is not None:
        check(args.out)
