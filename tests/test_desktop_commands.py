"""Composed folder commands use a single synthetic directory, never local drive discovery."""

import os
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from datetime import datetime
from unittest.mock import Mock

import pytest

from pcp import desktop_commands as commands
from pcp import desktop_fs
from pcp.desktop_commands import Command, CopyPlan, FolderCommands

MARCH = "2024-03-01T00:00:00+00:00"
FEB = "2024-02-29T23:59:59+00:00"


def put(folder, name, data=b"x", date=MARCH):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    stamp = datetime.fromisoformat(date).timestamp()
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture
def tree(desktop_tree_dir, monkeypatch):
    folder = desktop_tree_dir / "Synthetic"
    folder.mkdir()
    monkeypatch.setattr(desktop_fs, "_mounts", lambda: {})
    monkeypatch.setattr(desktop_fs, "_fixed", lambda _: True)
    fs = desktop_fs.SafeFS({"Folder": folder}, None)
    return folder, FolderCommands(fs)


def live():
    return True


def follow(cmds, *steps):
    page = cmds.view(Command(), live)
    for step in steps:
        assert page[2] is None
        options = dict(page[1])
        assert len(options) == len(page[1])
        page = cmds.view(options[step], live)
    lines, links, plan = page
    return "\n".join(lines), dict(links), plan


def test_largest_files_sort_group_and_filter_without_reading_bodies(tree, monkeypatch):
    folder, cmds = tree
    put(folder, "Zebra.txt", b"88888888", FEB)
    put(folder, "Readme.md", b"1234567")
    put(folder, "view.JPG", b"abcd")
    put(folder, "other", b"z")
    put(folder, "Summer/island.heic", b"123456789")
    put(folder, "credentials.txt", b"x" * 100)
    put(folder, ".hidden/file.jpg", b"x" * 100)
    for method in ("read", "mkdir", "copy", "write"):
        monkeypatch.setattr(
            cmds.fs, method, Mock(side_effect=AssertionError("Preview cannot read bodies or write"))
        )
    start, _, _ = follow(cmds)
    assert "COUNT 4 files · TOTAL 20 bytes" in start and "Summer" not in start
    ranked, _, _ = follow(cmds, "SORT SIZE", "RECURSIVE", "TOP 3")
    assert str(folder) not in ranked and "credentials" not in ranked and ".hidden" not in ranked
    assert "COUNT 5 files · TOTAL 29 bytes" in ranked and "COVERAGE COMPLETE" in ranked
    assert '1 │ "Summer/island.heic" │ 9' in ranked
    assert '2 │ "Zebra.txt" │ 8' in ranked and '3 │ "Readme.md" │ 7' in ranked
    assert "4 │" not in ranked
    text, links, _ = follow(cmds, "RECURSIVE", "FILTER TEXT", "SORT DATE")
    assert "COUNT 2 files · TOTAL 15 bytes" in text
    assert '1 │ "Readme.md"' in text and '2 │ "Zebra.txt"' in text
    assert "COPY BY MONTH" not in links
    photos, _, _ = follow(cmds, "RECURSIVE", "FILTER PHOTOS", "SORT EXTENSION")
    assert '1 │ "Summer/island.heic"' in photos and '2 │ "view.JPG"' in photos
    months, _, _ = follow(cmds, "RECURSIVE", "GROUP MONTH", "SORT SIZE")
    assert '1 │ "2024-03" │ 4 │ 21' in months and '2 │ "2024-02" │ 1 │ 8' in months
    ext, _, _ = follow(cmds, "FILTER TEXT", "ALL FILES", "GROUP EXTENSION")
    assert '".jpg" │ 1 │ 4' in ext and '"(no extension)" │ 1 │ 1' in ext
    reset, _, _ = follow(cmds, "RECURSIVE", "THIS FOLDER", "GROUP MONTH", "LIST FILES")
    assert reset == start
    preview, _, plan = follow(cmds, "RECURSIVE", "COPY BY MONTH")
    assert len(plan.items) == 2 and "PREVIEW" in preview


def test_top_limits_stable_paging_and_change_detection(tree):
    folder, cmds = tree
    for i in range(28):
        put(folder, f"sample-{i:02}.txt")
    for n in (3, 10, 25):
        first, links, _ = follow(cmds, f"TOP {n}")
        assert "NEXT" not in links and f"sample-{n - 1:02}.txt" in first and f"sample-{n:02}.txt" not in first
    page, links, _ = follow(cmds, "TOP 3", "SHOW ALL")
    last, _, _ = follow(cmds, "NEXT")
    assert "sample-27.txt" not in page and '26 │ "sample-25.txt"' in last
    assert follow(cmds, "NEXT", "PREV")[0] == page
    put(folder, "extra.jpg")
    for key in ("NEXT", "COPY BY MONTH"):
        lines, options, plan = cmds.view(links[key], live)
        assert plan is None and "changed" in lines[-1]
        assert dict(options)["BACK TO LIST"] == Command()


def test_preview_is_immutable_and_copy_reuses_folders_without_touching_originals(tree):
    folder, cmds = tree
    originals = [
        put(folder, "snow.JPG", b"winter", FEB),
        put(folder, "Album/Ä 2.heic", b"heic"),
        put(folder, "Album/3.webp", b"webp"),
    ]
    put(folder, "2024-02/earlier.jpg", b"keep")
    put(folder, "Album/other.txt")
    before = [(item.read_bytes(), item.stat().st_mtime_ns) for item in originals]
    _, _, shallow = follow(cmds, "COPY BY MONTH")
    assert len(shallow.items) == 1
    text, options, plan = follow(cmds, "RECURSIVE", "FILTER PHOTOS", "COPY BY MONTH")
    assert isinstance(plan, CopyPlan) and plan.total_bytes == 14 and len(plan.items) == 3
    assert set(options) == {"BACK TO LIST"}
    assert '"snow.JPG" → "2024-02/snow.JPG"' in text
    assert '"Album/Ä 2.heic" → "2024-03/Ä 2.heic"' in unicodedata.normalize("NFC", text)
    assert "earlier.jpg" not in text and not (folder / "2024-03").exists()
    assert not (folder / "2024-02/snow.JPG").exists()
    assert {plan, follow(cmds, "RECURSIVE", "COPY BY MONTH")[2]} == {plan}
    with pytest.raises(FrozenInstanceError):
        plan.items[0].month = "2022-01"
    result = cmds.execute(plan, live)
    assert "Copied 3 photos (14 bytes) into 2 month folders." in result
    assert [(item.read_bytes(), item.stat().st_mtime_ns) for item in originals] == before
    for item in plan.items:
        assert (folder / item.month / item.source.name).read_bytes() == folder.joinpath(
            *item.source.parts
        ).read_bytes()
    assert (folder / "2024-02/earlier.jpg").read_bytes() == b"keep"
    assert not (folder / "2024-03/other.txt").exists()
    with pytest.raises(ValueError):
        cmds.execute(plan, live)
    assert follow(cmds, "RECURSIVE", "COPY BY MONTH")[2] is None


@pytest.mark.parametrize("collision", ["Other/IMG.JPG", "2024-03/img.jpg", "2024-03"])
def test_any_conflict_blocks_whole_preview(tree, collision):
    folder, cmds = tree
    put(folder, "img.jpg")
    put(folder, "another.png", date=FEB)
    old = put(folder, collision, b"preserve")
    text, _, plan = follow(cmds, "RECURSIVE", "COPY BY MONTH")
    assert plan is None and ("conflict" in text or "already in use" in text)
    assert old.read_bytes() == b"preserve" and not (folder / "2024-02").exists()


@pytest.mark.parametrize("change", ["source", "added", "redirect", "forged", "other grant"])
def test_stale_or_altered_plan_fails_before_first_write(tree, change):
    folder, cmds = tree
    put(folder, "first.jpg", date=FEB)
    put(folder, "second.jpg")
    existing = folder / "2024-03"
    existing.mkdir()
    _, _, plan = follow(cmds, "COPY BY MONTH")
    if change == "source":
        (folder / "second.jpg").write_bytes(b"edited")
    elif change == "added":
        put(folder, "new.png")
    elif change == "redirect":
        existing.rename(folder.parent / "old")
        existing.mkdir()
    elif change == "other grant":
        cmds = FolderCommands(desktop_fs.SafeFS({"Folder": folder}, None))
    else:
        plan = replace(plan, items=(replace(plan.items[0], month="../outside"),))
    with pytest.raises(ValueError):
        cmds.execute(plan, live)
    assert not (folder / "2024-02").exists() and not list(existing.iterdir())
    assert not (folder.parent / "outside").exists()


def test_limits_exclusions_and_expiry_block_copy(tree, monkeypatch):
    folder, cmds = tree
    assert follow(cmds, "COPY BY MONTH")[2] is None
    with pytest.raises(ValueError):
        FolderCommands(desktop_fs.SafeFS({"Other": folder}, None))
    put(folder, "one.png", b"1" * 4)
    put(folder, "two.jpg", b"22")
    for attr, maximum in (("MAX_COPIES", 1), ("MAX_TOTAL", 5), ("MAX_FILE", 3), ("MAX_ENTRIES", 1)):
        with monkeypatch.context() as patch:
            patch.setattr(commands, attr, maximum)
            assert follow(cmds, "COPY BY MONTH")[2] is None
    put(folder, "More/three.jpg")
    with monkeypatch.context() as patch:
        patch.setattr(commands, "MAX_FOLDERS", 1)
        text, _, plan = follow(cmds, "RECURSIVE", "COPY BY MONTH")
        assert "PARTIAL" in text and plan is None
    with pytest.raises(ValueError):
        cmds.view(Command(), lambda: False)
    plan = follow(cmds, "COPY BY MONTH")[2]
    with pytest.raises(ValueError):
        cmds.execute(plan, lambda: False)
    assert not (folder / "2024-03").exists()


def test_expiry_after_first_copy_reports_partial_and_stops(tree, monkeypatch):
    folder, cmds = tree
    put(folder, "a.jpg")
    put(folder, "b.jpg")
    plan = follow(cmds, "COPY BY MONTH")[2]
    copy = cmds.fs.copy
    active = True

    def stop_after_one(*args, **kwargs):
        nonlocal active
        result = copy(*args, **kwargs)
        active = False
        return result

    monkeypatch.setattr(cmds.fs, "copy", stop_after_one)
    with pytest.raises(ValueError, match="Copy incomplete. 1 of 2 verified"):
        cmds.execute(plan, lambda: active)
    assert (folder / "2024-03/a.jpg").read_bytes() == b"x"
    assert not (folder / "2024-03/b.jpg").exists()


def test_collision_during_execution_and_simultaneous_attempts_do_not_overwrite(tree, monkeypatch):
    folder, cmds = tree
    src = put(folder, "source.jpg", b"original")
    plan = follow(cmds, "COPY BY MONTH")[2]
    copy = cmds.fs.copy
    dest = folder / "2024-03/source.jpg"

    def collide(*args, **kwargs):
        dest.write_bytes(b"unrelated")
        return copy(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cmds.fs, "copy", collide)
        with pytest.raises(ValueError, match="0 of 1 verified"):
            cmds.execute(plan, live)
    assert dest.read_bytes() == b"unrelated" and src.read_bytes() == b"original"
    dest.unlink()
    plan = follow(cmds, "COPY BY MONTH")[2]
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(cmds.execute, plan, live) for _ in range(2)]
        errors = [future.exception() for future in futures]
    assert errors.count(None) == 1 and any(isinstance(error, ValueError) for error in errors)
    assert src.read_bytes() == dest.read_bytes() == b"original"
