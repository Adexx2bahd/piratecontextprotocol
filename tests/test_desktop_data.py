"""Desktop storage and per-session navigation over temporary synthetic data only."""

import base64
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import pcp.desktop_data as module
from pcp.desktop_data import MAX_MEMORY, DesktopData
from pcp.desktop_relay import _binary, _page


@pytest.fixture
def data(desktop_tree_dir):
    return DesktopData(desktop_tree_dir / "app")


def find(links, label):
    return next(row["node"] for row in links if row["label"].startswith(label))


def follow(data, page, label):
    result = data.view(find(page["links"], label))
    if "mime" in result:
        _binary(result)
    else:
        _page(**result)
    return result


def display(data, path):
    (item,) = data.select_files([str(path)])
    return data.view(data.entries([item["id"]])[0]["node"])


def test_memory_persistence_edit_limits_and_receipts(data, desktop_tree_dir):
    assert data.memories() == []
    draft = "Prüfung\r\n437 Euro/--/note/add/Anderes"
    key = data.add_memory(draft)
    assert data.memories() == [dict(id=key, text=draft.replace("\r\n", "\n"))]
    for invalid in ("", " ", "ü" * (MAX_MEMORY // 2 + 1), "x\x00"):
        with pytest.raises(ValueError):
            data.update_memory(key, invalid)
    data.update_memory(key, "≤ 437 Euro")
    other = DesktopData(desktop_tree_dir / "app")
    assert other.memories() == [dict(id=key, text="≤ 437 Euro")]
    for invalid in (key + "/--/note/add/extra", "999999"):
        with pytest.raises(ValueError):
            data.remove_memory(invalid)
    other.remove_memory(key)
    assert not data.memories()
    assert data._store.get_workspace_version(data._wid) == 3
    assert all(g.revoked for g in data._store.list_grants())


def test_threaded_access_to_memory(data):
    with ThreadPoolExecutor(max_workers=4) as executor:
        ids = list(executor.map(data.add_memory, [f"Test {n}" for n in range(10)]))
    assert len(set(ids)) == 10 and {m["id"] for m in data.memories()} == set(ids)


def test_only_selected_names_and_contents_are_reachable(data, desktop_tree_dir):
    project = desktop_tree_dir / "Project"
    for folder in ("Alpha", "Beta", ".private"):
        child = project / folder / "README.md"
        child.parent.mkdir(parents=True)
        child.write_text(f"{folder} contents", encoding="utf-8")
    (project / "Alpha/.env").write_text("hidden")
    selected = data.select_files([str(project)])
    assert [s["name"] for s in selected] == ["Project/Alpha/README.md", "Project/Beta/README.md"]
    assert str(desktop_tree_dir) not in str(selected)
    assert not data.select_files([str(project)])
    root = data.entries([selected[0]["id"]])
    assert len(root) == 1
    top = data.view(find(root, "DIR Project"))
    assert "Beta" not in repr(top) and ".private" not in repr(top)
    nested = follow(data, top, "DIR Alpha")
    assert follow(data, nested, "UP") == top
    token = find(nested["links"], "FILE README.md")
    for invalid in (
        selected[0]["id"],
        selected[1]["id"],
        "../../Project/Beta/README.md",
        token + "_raw",
        "root",
    ):
        with pytest.raises(ValueError):
            data.view(invalid)
    document = data.view(token)
    assert "1 │ Alpha contents" in document["lines"]
    assert str(desktop_tree_dir) not in str(document)
    assert follow(data, document, "UP") == nested
    assert base64.b64decode(follow(data, document, "DOWNLOAD")["data"]) == b"Alpha contents"
    old = find(document["links"], "DOWNLOAD")
    data.entries([selected[1]["id"]])
    for expired in (token, old):
        with pytest.raises(ValueError):
            data.view(expired)
    data.forget_files([selected[1]["id"]])
    with pytest.raises(ValueError):
        data.entries([selected[1]["id"]])
    assert not data.entries([])
    assert not list((desktop_tree_dir / "app/uploads").iterdir())
    assert b"README.md" not in (desktop_tree_dir / "app/desktop.db").read_bytes()
    assert not DesktopData(desktop_tree_dir / "app").uploads()


def test_managed_copy_duplicate_name_change_and_removal(desktop_tree_dir, data):
    source = desktop_tree_dir / "memo.txt"
    source.write_text("before")
    (first,) = data.import_uploads([str(source), str(source)])
    assert data.import_uploads([str(source)]) == []
    source.write_text("after")
    (second,) = data.import_uploads([str(source)])
    assert second["name"] == "memo (2).txt"
    assert first["id"] != second["id"]
    source.unlink()
    reopened = DesktopData(desktop_tree_dir / "app")
    assert reopened.uploads() == [first, second]
    links = reopened.entries([first["id"]])
    old = find(links, "FILE memo.txt")
    assert "1 │ before" in reopened.view(old)["lines"]
    reopened.remove_upload(first["id"])
    assert data.uploads() == [second]
    assert len(list((desktop_tree_dir / "app/uploads").iterdir())) == 1
    with pytest.raises(ValueError):
        reopened.view(old)
    with pytest.raises(ValueError):
        data.remove_upload("../desktop.db")


def test_batch_rollback_never_publishes_any_file(data, desktop_tree_dir):
    first = desktop_tree_dir / "first.md"
    first.write_text("content")
    invalid = desktop_tree_dir / "nonexistent"
    with pytest.raises(ValueError) as error:
        data.import_uploads([str(first), str(invalid)])
    assert str(desktop_tree_dir) not in str(error.value)
    assert data.uploads() == [] and not list((desktop_tree_dir / "app/uploads").iterdir())
    with pytest.raises(ValueError):
        data.select_files([str(first), str(invalid)])
    assert len(data.select_files([str(first)])) == 1
    with pytest.raises(ValueError):
        data.select_files([str(desktop_tree_dir / "app/desktop.db")])


def test_temporary_file_changed_during_navigation(data, desktop_tree_dir):
    selected = desktop_tree_dir / "report.txt"
    selected.write_text("old")
    page = display(data, selected)
    token = find(page["links"], "DOWNLOAD")
    selected.write_text("No longer the file reviewed by the owner.")
    with pytest.raises(ValueError):
        data.view(token)


def test_hidden_and_reparse_paths_are_excluded(data, desktop_tree_dir):
    path = desktop_tree_dir / ".env"
    path.write_text("hidden")
    with pytest.raises(ValueError):
        data.select_files([str(path)])
    for flag in (stat.FILE_ATTRIBUTE_REPARSE_POINT, stat.FILE_ATTRIBUTE_HIDDEN, stat.FILE_ATTRIBUTE_SYSTEM):
        fake = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=flag)
        assert module._unsafe(desktop_tree_dir / "folder", fake)


def test_app_directory_alias_excludes_all_descendants(desktop_tree_dir, monkeypatch):
    root = desktop_tree_dir / "visible"
    home = root / "DesktopData"
    alias = root / "desktopdata"
    data = DesktopData(home)
    (root / "public.md").write_text("public")
    (home / "uploads" / "sub").mkdir()
    (home / "uploads" / "sub" / "private.txt").write_text("private")
    if not alias.exists():
        # Model a case-insensitive directory lookup on a case-sensitive CI filesystem.
        (alias / "uploads" / "sub").mkdir(parents=True)
        (alias / "uploads" / "sub" / "private.txt").write_text("private")
        stat_before = Path.lstat
        monkeypatch.setattr(Path, "lstat", lambda p: stat_before(home if p == alias else p))
    for path in (alias, alias / "uploads", alias / "uploads" / "sub" / "private.txt"):
        for select in (data.select_files, data.import_uploads):
            with pytest.raises(ValueError, match="app data folder"):
                select([str(path)])
    assert [r["name"] for r in data.select_files([str(root)])] == ["visible/public.md"]
    assert not data.uploads()


def test_no_directories_created_through_a_link(desktop_tree_dir):
    real = desktop_tree_dir / "real"
    real.mkdir()
    link = desktop_tree_dir / "linked"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("This platform does not allow symlinks for the test user.")
    with pytest.raises(ValueError):
        DesktopData(link / "new" / "owner")
    assert not list(real.iterdir())


def test_no_directories_created_through_a_windows_junction(desktop_tree_dir, monkeypatch):
    parent = desktop_tree_dir / "junction"
    parent.mkdir()
    previous = Path.lstat
    junction = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
    monkeypatch.setattr(Path, "lstat", lambda p: junction if p == parent else previous(p))
    with pytest.raises(ValueError):
        DesktopData(parent / "nested" / "owner")
    assert not list(parent.iterdir())


@pytest.mark.parametrize("windows", [False, True])
def test_hidden_appdata_is_only_allowed_for_managed_paths(desktop_tree_dir, monkeypatch, windows):
    hidden = desktop_tree_dir / ("AppData" if windows else "private")
    temp = hidden / "temp"
    temp.mkdir(parents=True)
    source = temp / "report.txt"
    source.write_text("test")
    previous = Path.lstat
    monkeypatch.setattr(stat, "UF_HIDDEN", 0x8000, raising=False)
    attrs = SimpleNamespace(
        st_mode=stat.S_IFDIR,
        st_file_attributes=stat.FILE_ATTRIBUTE_HIDDEN if windows else 0,
        st_flags=0 if windows else stat.UF_HIDDEN,
    )
    monkeypatch.setattr(Path, "lstat", lambda p: attrs if p == hidden else previous(p))
    data = DesktopData(hidden / "local" / "application")
    assert data.memories() == []
    with pytest.raises(ValueError, match="Hidden files"):
        data.select_files([str(source)])


def test_directory_symlink_and_swapped_ancestor(data, desktop_tree_dir):
    selected = desktop_tree_dir / "chosen"
    secret = desktop_tree_dir / "private"
    for folder in (selected, secret):
        folder.mkdir()
        (folder / "f.md").write_text(folder.name)
    try:
        (selected / "outside").symlink_to(secret, target_is_directory=True)
        (selected / "other.md").symlink_to(secret / "f.md")
    except OSError:
        pytest.skip("This platform does not allow symlinks for the test user.")
    with pytest.raises(ValueError):
        data.select_files([str(selected / "outside/f.md")])
    (item,) = data.select_files([str(selected)])
    root = data.entries([item["id"]])
    top = data.view(root[0]["node"])
    selected.rename(desktop_tree_dir / "old")
    selected.symlink_to(secret, target_is_directory=True)
    with pytest.raises(ValueError):
        follow(data, top, "FILE")


def test_excerpts_number_lines_split_long_lines_and_bound_text(data, desktop_tree_dir):
    source = desktop_tree_dir / "notes.md"
    source.write_text("z\n" * 300 + "ü" * 35000 + "\nfinal\n", encoding="utf-8")
    first = display(data, source)
    assert "300 │ z" in first["lines"]
    second = follow(data, first, "NEXT")
    third = follow(data, second, "NEXT")
    assert second["lines"][1] == third["lines"][1]
    assert "301+32768 │ " in third["lines"][3]
    assert "302 │ final" in third["lines"]
    assert follow(data, second, "PREV") == first
    source.write_bytes(b"\xff\0hello")
    assert "UTF-8" in str(display(data, source)["lines"])


def test_root_pagination_and_new_session_invalidation(data, desktop_tree_dir):
    files = [desktop_tree_dir / f"report {i:03}.txt" for i in range(165)]
    for file in files:
        file.write_text("example")
    selected = data.select_files([str(path) for path in files])
    first = data.entries([x["id"] for x in selected])
    assert len(first) == 81
    _page([], first)
    second = data.view(find(first, "NEXT"))
    assert follow(data, second, "PREV")["links"] == first
    third = follow(data, second, "NEXT")
    assert len(third["links"]) == 6 and follow(data, third, "PREV") == second
    data.entries([x["id"] for x in selected])
    with pytest.raises(ValueError):
        data.view(find(first, "NEXT"))
    data.entries([])
    with pytest.raises(ValueError):
        data.view(find(third["links"], "FILE"))


def test_size_boundary_binary_and_malformed_media(data, desktop_tree_dir, monkeypatch):
    monkeypatch.setattr(module, "MAX_RAW", 16)
    raw = desktop_tree_dir / "test.bin"
    raw.write_bytes(bytes(range(16)))
    assert follow(data, display(data, raw), "DOWNLOAD")["mime"] == "application/octet-stream"
    raw.write_bytes(bytes(range(17)))
    large = display(data, raw)
    assert "12 MiB" in str(large["lines"]) and not any(
        l["label"].startswith("DOWNLOAD") for l in large["links"]
    )
    pdf = desktop_tree_dir / "fake.pdf"
    pdf.write_bytes(b"not pdf")
    bogus = display(data, pdf)
    assert "Could not read" in str(bogus)
    assert follow(data, bogus, "DOWNLOAD")["mime"] == "application/octet-stream"
    image = desktop_tree_dir / "fake.png"
    image.write_bytes(b"not png")
    with pytest.raises(ValueError):
        follow(data, display(data, image), "IMAGE")


def test_image_preview_metadata_and_original_file(data, desktop_tree_dir):
    image = desktop_tree_dir / "pixel.png"
    metadata = PngInfo()
    metadata.add_text("Description", "fake-private-description")
    Image.new("RGB", (5, 5), "red").save(image, pnginfo=metadata)
    page = display(data, image)
    preview = follow(data, page, "IMAGE")
    assert preview["mime"] == "image/jpeg"
    assert b"fake-private-description" not in base64.b64decode(preview["data"])
    original = follow(data, page, "DOWNLOAD")
    assert base64.b64decode(original["data"]) == image.read_bytes()


def test_pdf_page_coverage_and_original_download(data, desktop_tree_dir):
    path = desktop_tree_dir / "reports.pdf"
    writer = PdfWriter()
    for title in ("Draft", "Approved"):
        page = writer.add_blank_page(150, 100)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 14 Tf 10 10 Td ({title}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)
    first = display(data, path)
    assert any("Draft" in s for s in first["lines"])
    second = follow(data, first, "NEXT")
    assert "PDF · Page 2/2" in second["lines"] and "1 │ Approved" in second["lines"]
    assert follow(data, second, "PREV") == first
    original = follow(data, second, "DOWNLOAD")
    assert original["mime"] == "application/pdf"
    assert base64.b64decode(original["data"]) == path.read_bytes()


@pytest.mark.parametrize("library", ["select_files", "import_uploads"])
def test_batch_keeps_identically_named_roots_separate_even_with_identical_data(
    desktop_tree_dir, data, library
):
    roots = [desktop_tree_dir / place / "Archive" for place in ("North", "South")]
    for path in roots:
        path.mkdir(parents=True)
        (path / "same.txt").write_bytes(b"identical")
        (path / "index.md").write_text("one" if path == roots[0] else "two")
    items = getattr(data, library)(list(map(str, roots)))
    assert {item["name"] for item in items} == {
        f"{top}/{name}" for top in ("Archive", "Archive (2)") for name in ("same.txt", "index.md")
    }
    root = data.entries([item["id"] for item in items])
    assert len(root) == 2
    for name, value in (("Archive", "one"), ("Archive (2)", "two")):
        folder = data.view(find(root, "DIR " + name + "/"))
        assert "1 │ " + value in follow(data, folder, "FILE index.md")["lines"]
        assert all(side not in str(folder) for side in ("North", "South"))


def test_repeated_temporary_pick_uses_only_the_current_relative_scope(desktop_tree_dir, data):
    one, two = desktop_tree_dir / "One" / "Archive", desktop_tree_dir / "Two" / "Archive"
    for folder in (one, two):
        folder.mkdir(parents=True)
        (folder / "a.txt").write_bytes(b"contents")
    first = data.select_files([str(one)])
    repeated = data.select_files([str(one)], include_existing=True)
    assert repeated == first
    other = data.select_files([str(two)], include_existing=True)
    assert other[0]["name"] == "Archive (2)/a.txt"
    bare = data.select_files([str(one / "a.txt")], include_existing=True)
    assert bare[0]["name"] == "a.txt"
    assert bare[0]["id"] != first[0]["id"]
    root = data.entries([bare[0]["id"]])
    assert len(root) == 1 and root[0]["label"].startswith("FILE a.txt")
    assert "Archive" not in repr(root)
