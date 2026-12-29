"""Verify the boundary between the public source tree and local release outputs."""

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def release(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    return importlib.import_module("check_release")


@pytest.mark.parametrize(
    "path",
    [
        "secrets/build.env",
        "credentials/SigningKey.p8",
        "private/review.md",
        "dist/log.txt",
        "kit-dist/anything.whl.sha256",
        "desktop/pcp-fixture-test/notes.txt",
        "desktop/ci-fixtures-12345/screen.png",
        "desktop/Freebotter QA work/plan.txt",
        "desktop/installer/Setup.EXE",
        "desktop/local.keychain-db",
        "desktop/src-tauri/binaries/pcp-owner",
        "desktop/src-tauri/target/release/app",
        "desktop/src-tauri/gen/schemas/index.json",
        "tmp-check/debug.py",
        "user/desktop.db-wal",
    ],
)
def test_exclude_local_data_and_binaries(release, path):
    with pytest.raises(ValueError, match="Unexpected release file"):
        release.check_paths([path])


def test_require_readme_images_and_linked_guides(release):
    tree = {
        "README.md": b'<picture><source srcset="assets/mobile.png"><img src="assets/main.jpg"></picture>',
        "desktop/README.md": b'[Start](../docs/guide.md) <a href="../LICENSE">MIT</a>',
        "assets/mobile.png": b"",
        "assets/main.jpg": b"",
        "docs/guide.md": b"",
        "desktop/models/blink.q4": b"",
        "LICENSE": b"",
    }
    release.check_docs(tree)
    for missing in ("assets/mobile.png", "assets/main.jpg", "docs/guide.md", "LICENSE"):
        with pytest.raises(ValueError, match="Broken link"):
            release.check_docs({name: data for name, data in tree.items() if name != missing})
