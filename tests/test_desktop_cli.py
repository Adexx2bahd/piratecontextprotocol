"""Folder command tests use only a synthetic selection and the in-process parser."""

import pytest

from pcp import desktop_fs
from pcp.desktop_cli import CommandLine, parse


@pytest.fixture
def tree(desktop_tree_dir, monkeypatch):
    root = desktop_tree_dir / "Selection"
    private = root / "OwnerData"
    private.mkdir(parents=True)
    (private / "owner.txt").write_bytes(b"private")
    (root / ".hidden.txt").write_bytes(b"hidden")
    (root / "credentials.txt").write_bytes(b"restricted")
    (root / "notes.txt").write_bytes(b"North\nSouth\nnorth\nEast\n")
    (root / "Report files").mkdir()
    (root / "Report files" / "counts.txt").write_bytes(b"A,2\nB,10\nC,2\nD,3\n")
    (root / "tile.jpg").write_bytes(b"\xff\x00")
    monkeypatch.setattr(desktop_fs, "_mounts", lambda: {})
    monkeypatch.setattr(desktop_fs, "_fixed", lambda _: True)
    monkeypatch.setattr(desktop_fs, "local_roots", lambda: {"Home": desktop_tree_dir})
    fs = desktop_fs.scoped_folder(root, private)
    return root, fs, CommandLine(fs, lambda: True)


def read(cli, text):
    lines, plan = cli.run(text)
    assert plan is None and lines[0].startswith("COVERAGE")
    return lines[1].splitlines()


def test_listing_and_query_stay_inside_visible_tree(tree):
    folder, _, cli = tree
    cwd = read(cli, "pwd")
    listing = "\n".join(read(cli, "ls -lS"))
    usage = "\n".join(read(cli, "du -a"))
    found = "\n".join(read(cli, "find . -name '*.txt'"))
    info = "\n".join(read(cli, "stat 'Report files/counts.txt'"))
    assert cwd == ["./"]
    assert "Report files/" in read(cli, "ls -t")
    assert "folder" in read(cli, "stat 'Report files'")[0]
    assert listing.index("notes.txt") < listing.index("tile.jpg")
    assert "counts.txt" in usage and "tile.jpg" in usage
    assert "notes.txt" in found and "Report files/counts.txt" in found and "tile.jpg" not in found
    assert "counts.txt" in info
    for output in [*cwd, listing, usage, found, info]:
        for excluded in [str(folder), "OwnerData", "owner.txt", ".hidden.txt", "credentials.txt"]:
            assert excluded not in output


def test_read_and_filter_pipelines(tree):
    _, _, cli = tree
    assert read(cli, "echo 'new note'") == ["new note"]
    assert read(cli, "cat notes.txt") == ["North", "South", "north", "East"]
    assert read(cli, "grep -inv north notes.txt") == ["2:South", "4:East"]
    assert read(cli, "cat notes.txt | grep -i north") == ["North", "north"]
    values = "cat 'Report files/counts.txt' | cut -d , -f 2"
    assert read(cli, values + " | sort -nru") == ["10", "3", "2"]
    assert [row.split() for row in read(cli, values + " | sort -n | uniq -c")] == [
        ["2", "2"],
        ["1", "3"],
        ["1", "10"],
    ]
    assert read(cli, values + " | sort -n | head -n 3 | tail -n 1 | wc -l") == ["1"]
    assert read(cli, "cat notes.txt | wc -lwc")[0].split() == ["4", "4", "23"]


def test_partial_results_are_labeled_and_never_used_for_a_creation(tree, monkeypatch):
    folder, _, cli = tree
    (folder / "many.txt").write_bytes(b"row\n" * 250)
    lines, plan = cli.run("cat many.txt")
    assert plan is None and "PARTIAL" in lines[0] and len(lines[1].splitlines()) <= 240
    monkeypatch.setattr(desktop_fs, "_MAX_VISIBLE", 1)
    lines, plan = cli.run("ls")
    assert plan is None and "PARTIAL" in lines[0]
    with pytest.raises(ValueError):
        cli.run("mkdir New")
    assert not (folder / "New").exists()


def test_creations_are_plans_with_exclusive_destinations(tree):
    folder, fs, cli = tree
    target = folder / "New folder"
    _, mkdir = cli.run("mkdir 'New folder'")
    assert mkdir and not target.exists()
    assert mkdir.execute(fs, lambda: True)
    assert target.is_dir()
    _, copy = cli.run("cp tile.jpg 'New folder/copy.jpg'")
    output = target / "copy.jpg"
    assert copy and not output.exists()
    assert copy.execute(fs, lambda: True)
    assert output.read_bytes() == (folder / "tile.jpg").read_bytes() == b"\xff\x00"
    with pytest.raises(ValueError):
        copy.execute(fs, lambda: True)
    assert output.read_bytes() == b"\xff\x00"


def test_stale_selection_expiry_and_collisions_never_replace_files(tree):
    folder, fs, cli = tree
    with pytest.raises(ValueError):
        CommandLine(fs, lambda: False).run("ls")
    _, copy = cli.run("cp notes.txt next.txt")
    assert copy
    with pytest.raises(ValueError):
        copy.execute(fs, lambda: False)
    (folder / "notes.txt").write_bytes(b"changed")
    with pytest.raises(ValueError):
        copy.execute(fs, lambda: True)
    target = folder / "next.txt"
    assert not target.exists()
    _, current = cli.run("cp notes.txt next.txt")
    target.write_bytes(b"external")
    with pytest.raises(ValueError):
        current.execute(fs, lambda: True)
    assert target.read_bytes() == b"external"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "unknown",
        "echo 'unterminated",
        "cat notes.txt |",
        "echo 1 | sort | sort | sort | sort | sort | sort",
        "cat ../notes.txt",
        "cat .hidden.txt",
        "cat OwnerData/owner.txt",
        "cat credentials.txt",
        "cat tile.jpg",
        "mkdir ../new",
        "mkdir .hidden",
        "cp notes.txt ../new.txt",
        "cp notes.txt credentials.txt",
        "cp notes.txt photo.jpg",
        "cp notes.txt notes.txt",
        "mkdir OwnerData",
        "cat notes.txt | mkdir next",
        "mkdir next | wc -l",
    ],
)
def test_parser_and_path_refusals(tree, text):
    folder, _, cli = tree
    with pytest.raises(ValueError) as err:
        cli.run(text)
    assert str(folder) not in str(err.value)
    assert not (folder / "next").exists()


def test_input_limits_and_denied_tokens_are_parser_only():
    for text in [
        "echo " + "ü" * 256,
        "echo " + "a " * 32,
        "echo 1; echo 2",
        "echo 1 > message.txt",
        "sudo",
        "SUDO",
        "rm",
        "del",
        "Remove-Item",
        "echo text | sudo",
        "echo text | sh",
        "powershell.exe",
        "echo ok | SC.EXE",
        "SC",
    ]:
        with pytest.raises(ValueError):
            parse(text)
