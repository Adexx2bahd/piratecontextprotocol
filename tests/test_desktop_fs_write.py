"""Checked writes below a synthetic root, never the machine's live roots."""

import os
import shutil
import stat
import struct
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pcp import desktop_data
from pcp import desktop_fs as fs


@pytest.fixture
def tree(desktop_tree_dir, monkeypatch):
    folder = desktop_tree_dir / "Sandbox"
    private = folder / "OwnerData"
    private.mkdir(parents=True)
    (private / "memo.txt").write_text("private", encoding="utf-8")
    mounts = {}
    monkeypatch.setattr(fs, "_mounts", lambda: mounts)
    monkeypatch.setattr(fs, "_fixed", lambda _: True)
    scope = fs.SafeFS({"Demo": folder}, private)
    yield scope, scope.root("Demo"), folder, private, mounts
    assert not list(folder.rglob(".pcp-*"))


def test_create_direct_child_update_and_browse(tree):
    scope, root, folder, _, _ = tree
    projects = scope.mkdir(root, "Projects")
    assert projects.directory and scope.parent(projects) == root
    target = scope.write(projects, "proposal", name="Fjord ü.md")
    assert scope.parent(target) == projects
    assert scope.read(target, limit=8) == b"proposal"
    message = "Approved · 437 €\r\nNext\tstep\n"
    fresh = scope.write(target, message)
    assert fresh.version != target.version and fresh.size == len(message.encode())
    assert scope.read(fresh, limit=fresh.size) == message.encode()
    assert scope.children(projects, limit=5) == ([fresh], False)
    with pytest.raises(ValueError):
        scope.write(target, "stale")
    with pytest.raises(ValueError):
        scope.read(target, limit=100)
    assert (folder / "Projects" / target.name).read_bytes() == message.encode()
    cleared = scope.write(fresh, "")
    assert scope.read(cleared, limit=0) == b""


def test_windows_replacement_accepts_only_matching_inherited_rights():
    def descriptor(inherited):
        header = struct.pack("<BBHIIII", 1, 0, 0x8404 if inherited else 0x8004, 20, 0, 0, 32)
        sid = bytes.fromhex("010100000000000500000000")
        acl = struct.pack("<BBHHH", 2, 0, 48, 2, 0)
        entries = b"".join(struct.pack("<BBHI", kind, 16 if inherited else 0, 20, 1) + sid for kind in (1, 0))
        return header + sid + acl + entries

    staged, inherited = descriptor(False), descriptor(True)
    assert fs._same_windows_access(staged, inherited)
    assert fs._same_windows_access(inherited, inherited)
    for offset in range(len(inherited)):
        changed = bytearray(inherited)
        changed[offset] ^= 1
        assert not fs._same_windows_access(staged, bytes(changed))


def test_names_and_selection_boundaries(tree):
    scope, root, folder, private, _ = tree
    for name in [
        "",
        ".",
        "..",
        "/outside.txt",
        "../outside.txt",
        "nested/a.txt",
        "nested\\a.txt",
        "C:note",
        ".hidden",
        "X\0Y",
        "A\nB",
        ".env",
        "credentials.txt",
        "id_ed25519",
        "auth.json",
        "Chrome",
        "Mail",
        "LOCAL STATE",
        "Desktop.db",
        "name. ",
        "a" * 256,
    ]:
        for create in (
            lambda: scope.check_destination(root, name),
            lambda: scope.mkdir(root, name),
            lambda: scope.write(root, "x", name=name),
        ):
            with pytest.raises(ValueError) as err:
                create()
            assert str(folder) not in str(err.value)
    for create in (
        lambda: scope.check_destination(root, private.name),
        lambda: scope.mkdir(root, private.name),
        lambda: scope.write(root, "x", name=private.name),
    ):
        with pytest.raises(ValueError):
            create()
    assert set(folder.iterdir()) == {private}
    other = fs.SafeFS({"Demo": folder}, private)
    for invalid in [other.root("Demo"), replace(root, parts=("..",)), replace(root, version="fake")]:
        with pytest.raises(ValueError):
            scope.write(invalid, "x", name="sample")
        with pytest.raises(ValueError):
            scope.mkdir(invalid, "sample")
    system = fs.SafeFS({"/": folder}, private)
    for name in ["etc", "boot", "Windows", "usr"]:
        with pytest.raises(ValueError):
            system.mkdir(system.root("/"), name)


def test_no_overwrite_on_collision_wrong_target_or_changed_file(tree):
    scope, root, folder, _, _ = tree
    scope.check_destination(root, "memo.txt")
    item = scope.write(root, "original", name="memo.txt")
    old = folder / "memo.txt"
    for action in [
        lambda: scope.check_destination(root, "memo.txt"),
        lambda: scope.write(root, "change", name="memo.txt"),
        lambda: scope.mkdir(root, "memo.txt"),
        lambda: scope.write(root, "change"),
        lambda: scope.write(item, "change", name="other.txt"),
        lambda: scope.mkdir(item, "other"),
    ]:
        with pytest.raises(ValueError):
            action()
    assert old.read_text() == "original"
    old.write_text("external edit", encoding="utf-8")
    with pytest.raises(ValueError):
        scope.write(item, "stale")
    assert old.read_text() == "external edit"
    assert not (folder / "other.txt").exists()


def test_selected_stamp_exact_upgrade_and_stale_refusal(tree):
    _, _, folder, private, _ = tree
    path = folder / "selected.md"
    path.write_bytes(b"old")
    original = desktop_data._stamp(path.lstat())
    data = "new\n437 €".encode()
    stamp = fs.replace_selected(path, original, data, private=private)
    assert stamp == desktop_data._stamp(path.lstat()) and stamp != original
    assert path.read_bytes() == data
    with pytest.raises(ValueError):
        fs.replace_selected(path, original, b"old")
    changed = fs.replace_selected(path, stamp, b"second")
    assert changed == desktop_data._stamp(path.lstat()) and path.read_bytes() == b"second"
    for hidden in [private / "memo.txt", folder / ".hidden.txt", folder / "passwords.txt"]:
        hidden.write_bytes(b"private")
        with pytest.raises(ValueError):
            fs.replace_selected(hidden, desktop_data._stamp(hidden.lstat()), b"new", private=private)
        assert hidden.read_bytes() == b"private"


def test_invalid_text_and_limits(tree):
    scope, root, folder, _, _ = tree
    for text in [b"raw bytes", None, "bad\x00text", "\ud800", "ü" * ((1 << 19) + 1)]:
        with pytest.raises(ValueError):
            scope.write(root, text, name="bad.txt")
    item = scope.write(root, "ü" * (1 << 19), name="max.txt")
    assert item.size == 1 << 20
    binary = folder / "binary.dat"
    for raw in [b"\xff\xfe", b"header\x00bytes", b"a" * ((1 << 20) + 1)]:
        binary.write_bytes(raw)
        found = next(i for i in scope.children(root, limit=5)[0] if i.name == "binary.dat")
        with pytest.raises(ValueError):
            scope.write(found, "replace")
        with pytest.raises(ValueError):
            fs.replace_selected(binary, desktop_data._stamp(binary.lstat()), b"new")
        assert binary.read_bytes() == raw


def test_mount_link_and_readonly_refusal(tree):
    scope, root, folder, _, mounts = tree
    item = scope.write(root, "old", name="data.txt")
    path = folder / "data.txt"
    os.link(path, folder / "alias")
    with pytest.raises(ValueError):
        scope.write(item, "other")
    with pytest.raises(ValueError):
        fs.replace_selected(path, desktop_data._stamp(path.lstat()), b"other")
    (folder / "alias").unlink()
    path.chmod(stat.S_IREAD)
    try:
        current = scope.children(root, limit=1)[0][0]
        with pytest.raises(ValueError):
            scope.write(current, "other")
    finally:
        path.chmod(stat.S_IREAD | stat.S_IWRITE)
    current = scope.children(root, limit=1)[0][0]
    mounts[path] = True
    with pytest.raises(ValueError):
        scope.write(current, "other")
    mounts.clear()
    mounts[folder] = False
    with pytest.raises(ValueError):
        scope.mkdir(root, "extra")
    with pytest.raises(ValueError):
        fs.replace_selected(path, desktop_data._stamp(path.lstat()), b"other")
    assert path.read_bytes() == b"old"


def test_symlink_swap_never_updates_link_target(tree):
    scope, root, folder, private, _ = tree
    item = scope.write(root, "before", name="memo.txt")
    path = folder / "memo.txt"
    path.unlink()
    try:
        path.symlink_to(private / "memo.txt")
    except OSError:
        pytest.skip("This account cannot create a symlink")
    with pytest.raises(ValueError):
        scope.write(item, "new")
    with pytest.raises(ValueError):
        fs.replace_selected(path, desktop_data._stamp(path.lstat()), b"new")
    with pytest.raises(ValueError):
        scope.write(root, "another", name="memo.txt")
    assert (private / "memo.txt").read_bytes() == b"private" and path.is_symlink()


@pytest.mark.parametrize("stage", ["flush", "publish", "readback", "racing edit"])
def test_failed_updates_leave_whole_files(tree, monkeypatch, stage):
    scope, root, folder, _, _ = tree
    item = scope.write(root, "original", name="memo.txt")
    path = folder / "memo.txt"
    with monkeypatch.context() as patch:
        if stage == "flush":
            patch.setattr(fs.os, "fsync", Mock(side_effect=OSError("disk full")))
        elif stage == "publish":
            patch.setattr(fs._Parent, "install", Mock(side_effect=OSError("cannot install")))
        elif stage == "readback":
            read = scope.read

            def reject(entry, *, limit):
                if entry != item:
                    raise ValueError
                return read(entry, limit=limit)

            patch.setattr(scope, "read", reject)
        else:
            publish = fs._Parent.install

            def change(parent, *args):
                path.write_bytes(b"concurrent edit")
                return publish(parent, *args)

            patch.setattr(fs._Parent, "install", change)
        with pytest.raises(ValueError):
            scope.write(item, "candidate")
    assert path.read_bytes() == (b"concurrent edit" if stage == "racing edit" else b"original")


@pytest.mark.skipif(os.name == "nt", reason="Windows pins directory handles against rename.")
def test_ancestor_swap_during_flush_fails_closed(tree, monkeypatch):
    scope, root, folder, private, _ = tree
    child = scope.mkdir(root, "Projects")
    item = scope.write(child, "initial", name="memo.txt")
    flush = os.fsync

    def move_parent(fd):
        flush(fd)
        (folder / "Projects").rename(folder / "old")
        (folder / "Projects").symlink_to(private, target_is_directory=True)

    monkeypatch.setattr(fs.os, "fsync", move_parent)
    with pytest.raises(ValueError):
        scope.write(item, "candidate")
    assert (folder / "old" / "memo.txt").read_text() == "initial"
    assert (private / "memo.txt").read_text() == "private"


def test_concurrent_creates_and_updates_only_one_wins(tree):
    scope, root, folder, _, _ = tree

    def attempt(item, label):
        try:
            return scope.write(item, label, name="memo.txt" if item.directory else None)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in range(2):
            outcomes = [pool.submit(attempt, root, str(n)) for n in range(4)]
            (root,) = [f.result() for f in outcomes if f.result() is not None]
            assert scope.read(root, limit=10) == (folder / "memo.txt").read_bytes()


@pytest.mark.skipif(os.name != "posix", reason="POSIX owner and mode bits")
def test_owner_and_mode_never_widen(tree, monkeypatch):
    scope, root, folder, _, _ = tree
    target = folder / "memo.md"
    target.write_bytes(b"old")
    target.chmod(0o640)
    current = scope.children(root, limit=1)[0][0]
    with monkeypatch.context() as patch:
        patch.setattr(fs.os, "geteuid", lambda: target.stat().st_uid + 1)
        with pytest.raises(ValueError):
            scope.write(current, "blocked")
        assert target.read_bytes() == b"old"
    new = scope.write(current, "approved")
    assert scope.read(new, limit=20) == b"approved" and stat.S_IMODE(target.stat().st_mode) == 0o640


@pytest.mark.skipif(sys.platform != "linux", reason="Linux extended attributes")
def test_linux_preserves_user_metadata_and_refuses_copy_errors(tree, monkeypatch):
    scope, root, folder, _, _ = tree
    target = folder / "memo.txt"
    target.write_bytes(b"old")
    try:
        os.setxattr(target, "user.pcp.test", b"fixture")
    except OSError:
        pytest.skip("This filesystem cannot set user extended attributes")
    current = scope.children(root, limit=1)[0][0]
    with monkeypatch.context() as patch:
        patch.setattr(fs.os, "setxattr", Mock(side_effect=OSError("cannot copy")))
        with pytest.raises(ValueError):
            scope.write(current, "blocked")
    assert target.read_bytes() == b"old"
    scope.write(current, "approved")
    assert os.getxattr(target, "user.pcp.test") == b"fixture"


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("setfacl"), reason="Linux ACL utility")
def test_linux_restrictive_acl_survives_replacement(tree):
    scope, root, folder, _, _ = tree
    target = folder / "memo.txt"
    target.write_bytes(b"old")
    if subprocess.run(["setfacl", "-m", f"u:{os.geteuid() + 1}:---", str(target)]).returncode:
        pytest.skip("ACLs unavailable on this filesystem")
    acl = os.getxattr(target, "system.posix_acl_access")
    current = scope.children(root, limit=1)[0][0]
    scope.write(current, "approved")
    assert os.getxattr(target, "system.posix_acl_access") == acl


def test_windows_failure_after_moving_backup_restores_original(tree, monkeypatch):
    _, _, folder, _, _ = tree
    original = folder / "memo.txt"
    original.write_bytes(b"before")

    def interrupted(target, source, backup):
        target.rename(backup)
        raise OSError("Replacement interrupted")

    monkeypatch.setattr(fs, "_windows_replace", interrupted)
    monkeypatch.setattr(fs, "os", SimpleNamespace(name="nt", path=os.path, rename=os.rename))
    with pytest.raises(OSError):
        fs._Parent(folder, 1).install("temp", "memo.txt", True)
    assert original.read_bytes() == b"before"


def test_scoped_folder_hides_parent_and_rechecks_approved_boundary(tree, monkeypatch):
    wider, outside, folder, private, mounts = tree
    chosen = folder / "Pictures" / "Trip"
    chosen.mkdir(parents=True)
    (chosen / "photo.jpg").write_bytes(b"\xff\xd8")
    (chosen.parent / "other.txt").write_bytes(b"outside")
    monkeypatch.setattr(fs, "local_roots", lambda: {"/": folder})
    scope = fs.scoped_folder(chosen, private)
    assert scope.roots == {"Folder": chosen}
    root = scope.root("Folder")
    assert not root.parts and scope.parent(root) is None
    (photo,), more = scope.children(root, limit=1)
    assert not more and photo.parts == ("photo.jpg",)
    with pytest.raises(ValueError):
        scope.copy(photo, outside)
    with pytest.raises(ValueError):
        wider.copy(photo, outside)
    mounts[chosen.parent] = True
    with pytest.raises(ValueError):
        scope.modified(photo)
    with pytest.raises(ValueError):
        fs.scoped_folder(chosen, private)
    mounts.clear()
    chosen.rename(chosen.parent / "Old")
    chosen.mkdir()
    with pytest.raises(ValueError):
        scope.root("Folder")


def test_scoped_folder_rejects_roots_private_and_excluded_ancestors(tree, monkeypatch):
    _, _, folder, private, _ = tree
    monkeypatch.setattr(fs, "local_roots", lambda: {"/": folder})
    excluded = [private / "Child", folder / ".hidden" / "Child", folder / "Windows" / "Child"]
    for path in excluded:
        path.mkdir(parents=True)
    for path in [
        *excluded,
        private,
        Path(folder.anchor),
        folder,
        folder.parent,
        folder / ".." / folder.name,
        folder / "Missing",
        Path("relative"),
        private / "memo.txt",
    ]:
        with pytest.raises(ValueError) as err:
            fs.scoped_folder(path, private)
        assert str(folder) not in str(err.value)


def test_scoped_folder_rejects_directory_alias(tree, monkeypatch):
    _, _, folder, private, _ = tree
    monkeypatch.setattr(fs, "local_roots", lambda: {"Home": folder})
    (folder / "Original" / "Trip").mkdir(parents=True)
    try:
        (folder / "Alias").symlink_to(folder / "Original", target_is_directory=True)
    except OSError:
        pytest.skip("This account cannot create a symlink")
    with pytest.raises(ValueError):
        fs.scoped_folder(folder / "Alias" / "Trip", private)


def test_copy_binary_unchanged_date_and_no_overwrite(tree):
    scope, root, folder, private, _ = tree
    path = folder / "Photo ü.jpg"
    payload = b"\xff\xd8\x00\r\n" * 250_000
    path.write_bytes(payload)
    os.utime(path, ns=(1_712_345_678_000_000_000, 1_712_345_678_123_456_700))
    original = path.stat()
    (source,), _ = scope.children(root, limit=5)
    assert scope.modified(source) == original.st_mtime_ns
    target = scope.mkdir(root, "Photos")
    copied = scope.copy(source, target)
    assert copied.name == source.name and scope.parent(copied) == target
    assert scope.modified(target) == (folder / target.name).stat().st_mtime_ns
    assert scope.read(copied, limit=len(payload)) == payload
    renamed = scope.copy(source, root, name="Second.jpg")
    assert scope.read(renamed, limit=len(payload)) == payload
    for op in [
        lambda: scope.copy(source, root),
        lambda: scope.copy(source, target),
        lambda: scope.copy(source, target, name="../hidden.jpg"),
        lambda: scope.copy(source, root, name=".hidden"),
        lambda: scope.copy(source, root, name=private.name),
        lambda: scope.copy(source, target, name="passwords.txt"),
        lambda: scope.copy(root, target),
        lambda: scope.copy(source, source),
        lambda: scope.modified(replace(source, version="forged")),
    ]:
        with pytest.raises(ValueError):
            op()
    assert source.size == len(payload) and scope.read(source, limit=len(payload)) == payload
    assert scope.modified(source) == original.st_mtime_ns
    assert not path.samefile(folder / "Photos" / copied.name)
    assert scope.read(copied, limit=len(payload)) == payload


def test_copy_rejects_expired_stale_oversized_and_linked_sources(tree):
    scope, root, folder, _, _ = tree
    source = scope.write(root, "original", name="first.txt")
    target = folder / "new.txt"
    for live in (lambda: False, lambda: not target.exists()):
        with pytest.raises(ValueError):
            scope.copy(source, root, name=target.name, live=live)
        assert not target.exists()
    path = folder / source.name
    os.link(path, folder / "alias.txt")
    with pytest.raises(ValueError):
        scope.copy(source, root, name=target.name)
    (folder / "alias.txt").unlink()
    with path.open("wb") as stream:
        stream.truncate(32 * 1024 * 1024 + 1)
    (large,), _ = scope.children(root, limit=5)
    with pytest.raises(ValueError):
        scope.modified(source)
    for item in (source, large):
        with pytest.raises(ValueError):
            scope.copy(item, root, name=target.name)
    assert not target.exists()


@pytest.mark.parametrize("race", ["collision", "source edit"])
def test_copy_race_leaves_external_changes_intact(tree, monkeypatch, race):
    scope, root, folder, _, _ = tree
    source = scope.write(root, "original", name="first.txt")
    original = folder / source.name
    target = folder / "new.txt"
    install = fs._Parent.install

    def competing_change(parent, *args):
        if race == "collision":
            target.write_bytes(b"competitor")
        else:
            original.write_bytes(b"concurrent edit")
        return install(parent, *args)

    monkeypatch.setattr(fs._Parent, "install", competing_change)
    with pytest.raises(ValueError):
        scope.copy(source, root, name=target.name)
    if race == "collision":
        assert target.read_bytes() == b"competitor" and original.read_bytes() == b"original"
    else:
        assert not target.exists() and original.read_bytes() == b"concurrent edit"
