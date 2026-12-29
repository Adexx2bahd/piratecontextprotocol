"""SafeFS tests only list synthetic directories. No user home, volume or network is enumerated."""

import os
import stat
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pcp import desktop_fs as fs


@pytest.fixture
def tree(desktop_tree_dir, monkeypatch):
    mounts = {}
    monkeypatch.setattr(fs, "_mounts", lambda: mounts)
    monkeypatch.setattr(fs, "_fixed", lambda drive: True)
    root = desktop_tree_dir / "Sandbox"
    private = root / "DesktopData"
    private.mkdir(parents=True)
    (private / "owner.txt").write_text("private")
    return root, private, mounts


def entries(reader, parent):
    rows, truncated = reader.children(parent, limit=4096)
    assert not truncated
    return {entry.name: entry for entry in rows}


def test_read_only_live_updates_and_parent(tree):
    root, private, _ = tree
    folder = root / "Projects"
    folder.mkdir()
    reader = fs.SafeFS({"Home": root, "unavailable": root / "missing"}, private)
    assert reader.roots == {"Home": root} and reader.excluded
    assert str(root) not in repr(reader.excluded)
    home = reader.root("Home")
    assert home.parts == () and home.name == home.root == "Home" and home.directory
    assert reader.parent(home) is None
    original = entries(reader, home)["Projects"]
    assert entries(reader, original) == {}
    path = folder / "Fjord.md"
    content = "Budget 437 €".encode()
    path.write_bytes(content)
    item = entries(reader, original)["Fjord.md"]
    assert item.parts == ("Projects", "Fjord.md") and not item.directory
    assert item.size == len(content) and str(root) not in repr(item)
    assert reader.parent(item) == original and reader.parent(original) == home
    assert len({item, entries(reader, original)["Fjord.md"]}) == 1
    with pytest.raises(FrozenInstanceError):
        item.size = 0
    assert reader.check(item) is None
    assert reader.read(item, limit=len(content)) == content
    with pytest.raises(ValueError):
        reader.read(item, limit=len(content) - 1)
    with pytest.raises(ValueError):
        reader.children(item, limit=1)
    with pytest.raises(ValueError):
        reader.read(original, limit=64)
    path.write_bytes(b"edited")
    current = entries(reader, original)["Fjord.md"]
    assert current.version != item.version
    assert reader.read(current, limit=8) == b"edited"
    for old in (reader.check, lambda x: reader.read(x, limit=100)):
        with pytest.raises(ValueError):
            old(item)
    path.unlink()
    with pytest.raises(ValueError):
        reader.check(current)


def test_scopes_and_forged_entries_are_rejected_before_io(tree, monkeypatch):
    root, private, _ = tree
    (root / "memo.txt").write_bytes(b"visible")
    first = fs.SafeFS({"A": root, "B": root}, private)
    second = fs.SafeFS({"A": root}, private)
    item = entries(first, first.root("A"))["memo.txt"]
    monkeypatch.setattr(fs.SafeFS, "_open", Mock(side_effect=AssertionError("unexpected path access")))
    for forged in (
        replace(item, parts=("..", "other.txt")),
        replace(item, parts=(str(private / "owner.txt"),)),
        replace(item, root="B"),
        replace(item, size=1),
        replace(item, version="fake"),
    ):
        with pytest.raises(ValueError):
            first.read(forged, limit=100)
        with pytest.raises(ValueError):
            first.parent(forged)
    with pytest.raises(ValueError):
        second.read(item, limit=100)


def test_exclusions_and_private_directory_relocation(tree):
    root, private, _ = tree
    for name in [
        ".env",
        "id_ed25519",
        "id_rsa.pub",
        "client.pem",
        "ssh_host_rsa_key",
        "wallet.dat",
        "secrets.yaml",
        "api-key.txt",
        "access_token.json",
        "credentials",
        "credentials.csv",
        "Service-Account.json",
        "recovery_codes.txt",
        "dev.credential-store",
        "private.key",
        "Login Data",
        "cookies.sqlite",
        "passwords.txt",
        "master.kdbx",
        "signing.p12",
        "env.local",
        "archive.db-wal",
        "session.keychain-db",
        "user.PFX",
        "config.ovpn",
    ]:
        (root / name).write_bytes(b"excluded")
    for folder in [
        ".hidden",
        "AppData",
        "Library",
        "Keychains",
        "Firefox",
        "Chrome",
        "User Data",
        "dev",
        "proc",
        "sys",
        "System",
        "Windows",
        "Volumes",
        "mnt",
        "etc",
    ]:
        (root / folder).mkdir()
    (root / "Documents").mkdir()
    (root / "Report.txt").touch()
    reader = fs.SafeFS({"/": root, "forbidden": private}, private)
    assert "forbidden" not in reader.roots
    home = reader.root("/")
    assert list(entries(reader, home)) == ["Documents", "Report.txt"]
    private.rename(root / "relocated")
    private.mkdir()
    (private / "replacement.txt").touch()
    assert list(entries(reader, home)) == ["Documents", "Report.txt"]
    assert reader.read(entries(reader, home)["Report.txt"], limit=0) == b""


def test_limited_one_level_listing_and_work_bound(tree, monkeypatch):
    root, private, _ = tree
    (root / "folder").mkdir()
    (root / "folder" / "inside").touch()
    for i in range(5):
        (root / f"{i}.txt").touch()
    reader = fs.SafeFS({"Home": root}, private)
    home = reader.root("Home")
    scan = os.scandir
    calls = []

    def spy(arg):
        calls.append(arg)
        return scan(arg)

    monkeypatch.setattr(fs.os, "scandir", spy)
    page, more = reader.children(home, limit=3)
    assert len(calls) == 1 and len(page) == 3 and more
    assert all(len(entry.parts) == 1 for entry in page)
    assert reader.children(home, limit=0) == ([], True)
    monkeypatch.setattr(fs, "_MAX_VISITED", 2)
    page, more = reader.children(home, limit=9999)
    assert len(page) <= 2 and more
    for limit in (-1, True):
        with pytest.raises(ValueError):
            reader.children(home, limit=limit)


def test_root_and_intermediate_replacement(tree):
    root, private, _ = tree
    folder = root / "Projects"
    folder.mkdir()
    (folder / "memo.md").write_bytes(b"visible")
    reader = fs.SafeFS({"Home": root}, private)
    home = reader.root("Home")
    projects = entries(reader, home)["Projects"]
    memo = entries(reader, projects)["memo.md"]
    folder.rename(root / "old")
    folder.mkdir()
    # Even moving the same file back cannot resurrect authorization through a new parent.
    (root / "old/memo.md").rename(folder / "memo.md")
    with pytest.raises(ValueError):
        reader.children(projects, limit=10)
    with pytest.raises(ValueError):
        reader.read(memo, limit=10)
    with pytest.raises(ValueError):
        reader.parent(memo)
    root.rename(root.with_name("original"))
    root.mkdir()
    with pytest.raises(ValueError):
        reader.root("Home")


def test_no_hard_links_or_special_files(tree):
    root, private, _ = tree
    path = root / "draft"
    path.write_bytes(b"visible")
    reader = fs.SafeFS({"Home": root}, private)
    home = reader.root("Home")
    item = entries(reader, home)["draft"]
    os.link(path, root / "other")
    if hasattr(os, "mkfifo"):
        os.mkfifo(root / "pipe")
    assert not entries(reader, home)
    with pytest.raises(ValueError):
        reader.read(item, limit=64)


@pytest.mark.skipif(fs._STATX is None, reason="Linux directory birth time check")
def test_immediate_directory_recreation_cannot_reuse_an_old_entry(tree):
    root, private, _ = tree
    directory = root / "gone"
    directory.mkdir()
    reader = fs.SafeFS({"Home": root}, private)
    home = reader.root("Home")
    old = entries(reader, home)["gone"]
    if not old._trail[-1][-1] or not old._trail[-1][-1][0]:
        pytest.skip("This test filesystem does not expose directory birth times.")
    directory.rmdir()
    directory.mkdir()
    assert entries(reader, home)["gone"].version != old.version
    with pytest.raises(ValueError):
        reader.check(old)


def test_directory_and_leaf_symlinks_are_excluded(tree):
    root, private, _ = tree
    try:
        (root / "redirect").symlink_to(private, target_is_directory=True)
        (root / "innocent.txt").symlink_to(private / "owner.txt")
    except OSError:
        pytest.skip("This test account cannot create symlinks.")
    reader = fs.SafeFS({"Home": root, "linked": root / "redirect"}, private)
    assert list(reader.roots) == ["Home"]
    assert not entries(reader, reader.root("Home"))


@pytest.mark.skipif(os.name == "nt", reason="Windows pins directory handles against rename.")
def test_ancestor_swap_while_reading_discards_bytes(tree, monkeypatch):
    root, private, _ = tree
    parent = root / "Projects"
    parent.mkdir()
    (parent / "memo").write_bytes(b"original")
    reader = fs.SafeFS({"Home": root}, private)
    folder = entries(reader, reader.root("Home"))["Projects"]
    item = entries(reader, folder)["memo"]
    fdopen = os.fdopen

    @contextmanager
    def swap(*args, **kwargs):
        with fdopen(*args, **kwargs) as stream:
            yield stream
        parent.rename(root / "gone")
        parent.symlink_to(private, target_is_directory=True)

    monkeypatch.setattr(fs.os, "fdopen", swap)
    with pytest.raises(ValueError) as err:
        reader.read(item, limit=100)
    assert str(root) not in str(err.value)


def test_mount_appearing_during_a_share_invalidates_subtree(tree):
    root, private, mounts = tree
    folder = root / "External"
    folder.mkdir()
    reader = fs.SafeFS({"Home": root}, private)
    home = reader.root("Home")
    before = entries(reader, home)["External"]
    mounts[folder] = True  # Simulate same-device bind mount.
    assert "External" not in entries(reader, home)
    with pytest.raises(ValueError):
        reader.check(before)
    mounts[root] = False  # Simulate a remote home.
    assert not fs.SafeFS({"Home": root}, private).roots
    with pytest.raises(ValueError):
        reader.root("Home")


def test_synthetic_device_tables_only(monkeypatch):
    table = fs._linux_mounts(
        [
            "1 0 0:1 / / rw - ext4 /dev/example rw",
            r"2 1 0:2 / /Remote\040Folder rw - nfs example:/export rw",
        ]
    )
    assert table == {Path("/"): True, Path("/Remote Folder"): False}
    home = PureWindowsPath("C:/Users/Example")
    monkeypatch.setattr(fs, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(fs, "Path", PureWindowsPath)
    monkeypatch.setattr(PureWindowsPath, "home", lambda: home, raising=False)
    monkeypatch.setattr(fs, "_fixed", lambda anchor: anchor == "C:\\")
    mock = SimpleNamespace(kernel32=SimpleNamespace(GetLogicalDrives=lambda: 0b11100))
    monkeypatch.setattr(fs.ctypes, "windll", mock, raising=False)
    assert fs.local_roots() == {"Home": home, "C:": PureWindowsPath("C:/")}


@pytest.mark.parametrize(
    "flag",
    [
        stat.FILE_ATTRIBUTE_REPARSE_POINT,
        stat.FILE_ATTRIBUTE_HIDDEN,
        stat.FILE_ATTRIBUTE_OFFLINE,
        stat.FILE_ATTRIBUTE_SYSTEM,
        0x00040000,
        0x00400000,
    ],
)
def test_windows_attributes_are_filtered(flag):
    assert not fs._flags_ok(SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=flag))


def test_windows_creation_time_matches_handle_and_persisted_path_stamp(monkeypatch):
    from pcp import desktop_data

    fields = dict(st_mode=stat.S_IFREG, st_dev=11, st_ino=22, st_size=33, st_mtime_ns=44, st_birthtime_ns=55)
    path = SimpleNamespace(**fields, st_ctime_ns=55)
    handle = SimpleNamespace(**fields, st_ctime_ns=66)
    monkeypatch.setattr(fs, "os", SimpleNamespace(name="nt"))
    expected = (11, 22, 33, 44, 55)
    assert fs._stamp(path, None) == fs._stamp(handle, 42) == expected
    assert desktop_data._stamp(path) == desktop_data._stamp(handle) == expected
    for key in ["st_dev", "st_ino", "st_size", "st_mtime_ns", "st_birthtime_ns"]:
        altered = SimpleNamespace(**(vars(handle) | {key: 99}))
        assert fs._stamp(altered, 42) != expected
    monkeypatch.setattr(fs, "os", SimpleNamespace(name="posix"))
    assert fs._stamp(handle, 42)[-1] == 66


def test_darwin_flags_and_users_firmlink(monkeypatch):
    monkeypatch.setattr(fs, "sys", SimpleNamespace(platform="darwin"))
    for flag in (0x8000, 0x40000000):
        assert not fs._flags_ok(SimpleNamespace(st_mode=stat.S_IFREG, st_flags=flag))
    info = SimpleNamespace(st_dev=32)
    fs.SafeFS._boundary(Path("/Users"), (4, 1), info)
    with pytest.raises(ValueError):
        fs.SafeFS._boundary(Path("/External"), (4, 1), info)
