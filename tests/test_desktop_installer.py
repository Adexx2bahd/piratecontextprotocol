"""Cross-platform checks for the native release metadata and Apple distribution gate."""

import ast
import importlib
import json
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
TAURI = ROOT / "desktop/src-tauri"


@pytest.fixture
def packaging(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "desktop/tools"))
    return importlib.import_module("build"), importlib.import_module("macos_release")


def test_installer_versions_and_branding_match(packaging, tmp_path, monkeypatch):
    build, _ = packaging
    config = build.desktop_config()
    assert config["identifier"] == "cx.pcp.desktop"
    manifest = tomllib.loads((TAURI / "Cargo.toml").read_text("utf-8"))["package"]
    packages = tomllib.loads((TAURI / "Cargo.lock").read_text("utf-8"))["package"]
    (crate,) = [pkg for pkg in packages if pkg["name"] == manifest["name"]]
    assert config["version"] == manifest["version"] == crate["version"]
    assert config["bundle"]["publisher"] in manifest["authors"]
    monkeypatch.setattr(build, "WORK", tmp_path)
    _, icon, _, resources = build.windows_resources()
    assert icon.is_file()
    description = resources.read_text(encoding="utf-8")
    ast.parse(description, mode="eval")
    assert description.count(repr(config["version"])) == 2
    assert "pcp-owner.exe" in description and "Freebotter" in description
    windows = json.loads((TAURI / "tauri.windows.conf.json").read_text(encoding="utf-8"))
    nsis = windows["bundle"]["windows"]["nsis"]
    assert nsis["installMode"] == "currentUser"
    for role in ("installerIcon", "uninstallerIcon"):
        assert (TAURI / nsis[role]).is_file()


def test_signature_needs_real_publisher_timestamp_and_hardened_runtime(packaging, tmp_path, monkeypatch):
    _, release = packaging
    monkeypatch.setattr(release, "check", Mock())
    lines = [
        "Authority=Developer ID Application: Example (ABCD123456)",
        "TeamIdentifier=ABCD123456",
        "Timestamp=1 Dec 2026 12:00:00",
        "CodeDirectory v=20500 flags=0x10000(runtime) hashes=123",
    ]
    metadata = Mock(return_value="\n".join(lines))
    monkeypatch.setattr(subprocess, "check_output", metadata)
    example = tmp_path / "Freebotter.app"
    assert release.signature(example) == "ABCD123456"
    for missing in lines:
        metadata.return_value = "\n".join(row for row in lines if row != missing)
        with pytest.raises(SystemExit):
            release.signature(example)
    assert release.signature(tmp_path / "sample.dmg", executable=False) == "ABCD123456"
    metadata.return_value = "Signature=adhoc\nTeamIdentifier=not set"
    with pytest.raises(SystemExit):
        release.signature(example, executable=False)


@pytest.mark.parametrize("status", ["Invalid", "In Progress", "Accepted"])
def test_staple_only_an_accepted_image(packaging, monkeypatch, tmp_path, status):
    _, release = packaging
    run = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps({"status": status})))
    staple = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(release, "check", staple)
    image = tmp_path / "test.dmg"
    if status == "Accepted":
        release.submit(image, "synthetic")
        staple.assert_called_once_with("xcrun", "stapler", "staple", image)
    else:
        with pytest.raises(SystemExit):
            release.submit(image, "synthetic")
        staple.assert_not_called()
    (command,) = run.call_args.args
    assert "--keychain-profile" in command
    assert "--password" not in command


def test_app_ticket_is_stapled_to_the_bundle_instead_of_the_transport_zip(packaging, monkeypatch, tmp_path):
    _, release = packaging
    app = tmp_path / "Freebotter.app"
    archive = tmp_path / "transport.zip"
    result = subprocess.CompletedProcess([], 0, '{"status":"Accepted"}')
    run, checks = Mock(return_value=result), Mock()
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(release, "check", checks)
    release.submit(archive, "synthetic", staple_to=app)
    release.verify_ticket(app)
    assert run.call_args.args[0][3] == archive
    assert [entry.args for entry in checks.call_args_list] == [
        ("xcrun", "stapler", "staple", app),
        ("xcrun", "stapler", "validate", app),
        ("syspolicy_check", "distribution", app),
    ]


def test_safety_acceptance_is_explicit_local_and_independent_of_write(tmp_path):
    import asyncio
    import sqlite3
    from contextlib import closing
    from datetime import datetime, timezone

    from pcp.desktop import Desktop

    version = json.loads((TAURI / "tauri.conf.json").read_text(encoding="utf-8"))["version"]
    home = tmp_path / "workspace"

    def record():
        with closing(sqlite3.connect(home / "desktop.db")) as db:
            assert [col[1] for col in db.execute("PRAGMA table_info(desktop_acceptance)")] == [
                "version",
                "accepted_at",
            ]
            return db.execute("SELECT * FROM desktop_acceptance").fetchall()

    async def scenario():
        owner = Desktop(home)
        assert not (await owner.command("state", {}))["safety_acknowledged"]
        assert not record()
        for bad in [
            {},
            {"accepted": False, "version": version},
            {"accepted": 1, "version": version},
            {"accepted": True, "version": "bad"},
            {"accepted": True, "version": version, "write": True},
        ]:
            with pytest.raises(ValueError):
                await owner.command("acknowledge_safety", bad)
        assert not record()
        owner = Desktop(home)
        start = datetime.now(timezone.utc).replace(microsecond=0)
        assert await owner.command("acknowledge_safety", {"accepted": True, "version": version})
        initial = record()
        assert len(initial) == 1 and initial[0][0] == version
        when = datetime.fromisoformat(initial[0][1])
        assert start <= when <= datetime.now(timezone.utc)
        assert await owner.command("acknowledge_safety", {"accepted": True, "version": "99.0.0"})
        owner = Desktop(home)
        assert (await owner.command("state", {}))["safety_acknowledged"]
        project = await owner.command("create_project", {"name": "North"})
        assert (await owner.command("state", {}))["safety_acknowledged"]
        assert record() == initial
        await owner.command("set_relay", {"relay": "local"})
        note = await owner.command("add_memory", {"text": "Synthetic note"})
        async with owner.listen():
            session = await owner.command("start", {"memories": [note], "project_id": project["id"]})
            assert not session["write"]
            assert all(value not in str(session) for value in (version, initial[0][1], "safety_acknowledged"))
            root = await owner.share.read("root")
            assert all(value not in str(root) for value in (version, initial[0][1], "safety_acknowledged"))
            await owner.command("stop", {})
        assert record() == initial

    asyncio.run(scenario())


def test_relay_revision_matches_both_embedded_languages():
    from pcp.desktop import RELAY_TERMS_VERSION

    for page in ("relay-terms", "relay-regeln"):
        terms = (ROOT / "desktop/legal" / f"{page}.txt").read_text(encoding="utf-8")
        assert terms.splitlines()[2] == "Version " + RELAY_TERMS_VERSION


def test_relay_agreement_precedes_connection_and_stays_private(tmp_path, monkeypatch):
    import asyncio
    import sqlite3
    from contextlib import closing
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock

    from pcp import desktop

    home = tmp_path / "workspace"
    rev = desktop.RELAY_TERMS_VERSION
    consent = {"accepted": True, "version": rev}
    connection = AsyncMock(side_effect=OSError("Synthetic no network"))
    monkeypatch.setattr(desktop.Share, "connect", connection)

    def receipts():
        with closing(sqlite3.connect(home / "desktop.db")) as db:
            cols = db.execute("PRAGMA table_info(desktop_relay_acceptance)").fetchall()
            assert [col[1] for col in cols] == ["version", "accepted_at"]
            return db.execute("SELECT * FROM desktop_relay_acceptance").fetchall()

    async def scenario():
        owner = desktop.Desktop(home)
        with pytest.raises(ValueError):
            await owner.command("accept_relay_terms", consent)
        await owner.command("acknowledge_safety", {"accepted": True, "version": "0.6.1"})
        note = await owner.command("add_memory", {"text": "Demo"})
        assert (await owner.command("preview", {"memories": [note]}))["ttl"] == 1800
        for address in ("https://pcp.cx/", "https://PCP.CX:443", "https://pcp.cx./"):
            assert await owner.command("set_relay", {"relay": address}) == desktop.DEFAULT_RELAY
            for selection in (
                {"memories": [note]},
                {"write": True},
                {"terminal": True, "ttl": 300},
                {"computer": True, "ttl": 300},
            ):
                with pytest.raises(ValueError, match="PCP Relay Terms"):
                    await owner.command("start", selection)
        connection.assert_not_awaited()
        for bad in (
            {},
            {"accepted": True},
            {"accepted": False, "version": rev},
            {"accepted": 1, "version": rev},
            dict(consent, privacy=True),
            dict(consent, version="outdated"),
        ):
            with pytest.raises(ValueError):
                await owner.command("accept_relay_terms", bad)
        assert not receipts()
        await owner.command("set_relay", {"relay": "local"})
        with pytest.raises(ValueError):
            await owner.command("accept_relay_terms", consent)
        async with owner.listen():
            session = await owner.command("start", {"memories": [note]})
            assert not session["write"]
        assert not receipts()
        await owner.command("set_relay", {"relay": "https://pcp.cx.example"})
        with pytest.raises(ValueError, match="Connection failed"):
            await owner.command("start", {"memories": [note]})
        connection.assert_awaited_once_with("https://pcp.cx.example")
        connection.reset_mock()
        await owner.command("set_relay", {"relay": desktop.DEFAULT_RELAY})
        start = datetime.now(timezone.utc).replace(microsecond=0)
        assert await owner.command("accept_relay_terms", consent)
        assert owner.share is None
        connection.assert_not_awaited()
        records = receipts()
        assert len(records) == 1 and records[0][0] == rev
        assert start <= datetime.fromisoformat(records[0][1]) <= datetime.now(timezone.utc)
        owner = desktop.Desktop(home)
        assert (await owner.command("state", {}))["relay_terms_accepted"] is True
        assert await owner.command("accept_relay_terms", consent)
        assert receipts() == records
        with pytest.raises(ValueError, match="Connection failed"):
            await owner.command("start", {"memories": [note]})
        connection.assert_awaited_once_with(desktop.DEFAULT_RELAY)
        await owner.command("set_relay", {"relay": "local"})
        async with owner.listen():
            session = await owner.command("start", {"memories": [note]})
            for view in (session, await owner.share.read("root")):
                assert rev not in str(view) and records[0][1] not in str(view)
        monkeypatch.setattr(desktop, "RELAY_TERMS_VERSION", "next")
        owner = desktop.Desktop(home)
        await owner.command("set_relay", {"relay": desktop.DEFAULT_RELAY})
        state = await owner.command("state", {})
        assert state["safety_acknowledged"] and not state["relay_terms_accepted"]
        with pytest.raises(ValueError, match="PCP Relay Terms"):
            await owner.command("start", {"memories": [note]})
        assert receipts() == records

    asyncio.run(scenario())
