"""Portable folder terminal actions and structured formats, only in a synthetic selection."""

import asyncio
import hashlib
import json
import os
from datetime import datetime, timezone

import pytest
import test_desktop_cli
import test_desktop_shell
from test_desktop import link
from test_desktop_cli import read
from test_desktop_session import named
from test_desktop_shell import BOTH, command, plan, running, view

from pcp import desktop_cli
from pcp.desktop_cli import CommandError
from pcp.desktop_formats import json_rows, table_rows

tree = test_desktop_cli.tree
folder = test_desktop_shell.folder

CSV = 'item,estimated cost,units\r\n"train, outbound",180.10,1\r\n"train\nback",71.90,1\r\nmeal,105,4\r\nroom,80.00,2\r\n'


def test_table_fields_quotes_pipes_and_decimal_arithmetic(tree):
    root, _, cli = tree
    (root / "trip.csv").write_bytes(CSV.encode())
    (root / "other.tsv").write_text("product\tcost\nA\t2.10\nB\t-1.10\nC\t\n", encoding="utf-8")
    (root / "Euro.csv").write_text('name;"amount, gross"\nGroceries;7.25\nOats;3.75\n', encoding="utf-8")
    assert read(cli, "csv count trip.csv") == ["4"]
    assert read(cli, "csv column 1 trip.csv | head -n 2") == ["train, outbound", "train\\nback"]
    assert read(cli, "cat trip.csv | csv sum 2") == ["437.00"]
    assert read(cli, "csv sum 'Estimated cost' trip.csv") == ["437.00"]
    assert read(cli, "csv column units trip.csv | sort -nru") == ["4", "2", "1"]
    assert read(cli, "csv sum 2 Euro.csv") == ["11.00"]
    assert read(cli, "tsv stats cost other.tsv") == [
        'COLUMN 2 │ "cost"',
        "COUNT 2 · EMPTY 1",
        "SUM 1.00",
        "MIN -1.10 · MAX 2.10",
        "MEAN 0.500000",
    ]
    assert read(cli, "csv columns trip.csv")[1] == '2 │ "estimated cost"'
    assert "4 data rows" in read(cli, "csv preview trip.csv")[0]


@pytest.mark.parametrize(
    "data,field",
    [
        ("a,b\n1,2\n", "missing"),
        ("a,A\n1,2\n", "A"),
        ("a,b\n1\n", "a"),
        ("x\ninvalid\n", "1"),
        ("a,b\n,4\n", "a"),
        ("a\n10\n", "2"),
        ('a,b\n"unterminated,2', "1"),
        ("a\n1e1000", "1"),
        ("a\nnan", "a"),
        ("a\n1", "0"),
    ],
)
def test_bad_tables_never_produce_a_guessed_result(data, field):
    with pytest.raises(CommandError):
        table_rows(data, "stats", field)


def test_json_pointers_retain_numbers_and_avoid_dynamic_evaluation(tree):
    folder, _, cli = tree
    subj = '{"key": "x", "list": [{"a/b": {"~": 123.00000000000000001}}, false, null]}'
    (folder / "records.json").write_text(subj)
    assert read(cli, "json keys records.json") == ['"key"', '"list"']
    assert read(cli, "json get /list/0/a~1b/~0 records.json") == ["123.00000000000000001"]
    assert read(cli, "cat records.json | json get /list | json length") == ["3"]
    assert read(cli, "json get /list/1 records.json") == ["false"]
    assert read(cli, "json get /list/2 records.json") == ["null"]
    assert json.loads("\n".join(read(cli, "json pretty records.json"))) == json.loads(subj)
    for pointer in ["/missing", "/list/01", "/list/-1", "list/0", "/list/0/a~2b"]:
        with pytest.raises(CommandError):
            json_rows(subj, "get", pointer)
    for text in ['{"a":1, "a":2}', "NaN", "-Infinity", '"\\ud800"', "[" * 50 + "1" + "]" * 50]:
        with pytest.raises(CommandError):
            json_rows(text, "pretty")


def test_content_comparison_and_find_scoping(tree, monkeypatch):
    folder, _, cli = tree
    day = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(desktop_cli.time, "time_ns", lambda: int(day * 1e9))
    copy = folder / "Report files" / "North & South.TXT"
    a = (folder / "notes.txt").read_bytes()
    copy.write_bytes(a)
    os.utime(copy, (day - 86400, day - 86400))
    (folder / "similar.txt").write_bytes(a.replace(b"North", b"Earth"))
    (folder / "empty.txt").touch()
    (folder / "large.bin").write_bytes(b"X" * 1025)
    assert read(cli, "find . -iname '*.txt' -mtime -2 -mtime +0") == ["Report files/North & South.TXT"]
    assert read(cli, "find . -maxdepth 1 -type d") == ["Report files"]
    assert read(cli, "find . -size +1K") == ["large.bin"]
    assert read(cli, "find . -type f -size 0") == ["empty.txt"]
    assert read(cli, "tree -d") == [".", "  Report files/"]
    assert all("counts" not in x for x in read(cli, "tree -L 1"))
    paths = "notes.txt 'Report files/North & South.TXT'"
    assert read(cli, "cmp " + paths) == ["Identical bytes."]
    assert read(cli, "diff " + paths) == ["Identical bytes."]
    diff = read(cli, "diff -u notes.txt similar.txt")
    assert "-North" in diff and "+Earth" in diff
    assert "Different" in read(cli, "cmp notes.txt similar.txt")[0]
    assert read(cli, "sha256sum notes.txt")[0].split()[0] == hashlib.sha256(a).hexdigest()
    copies = "\n".join(read(cli, "duplicates"))
    assert "2 identical files" in copies and "similar.txt" not in copies and "credentials" not in copies
    assert "North & South.TXT" in copies
    assert read(cli, "largest -n 1") == ["1025\tlarge.bin"]
    assert "KiB" in read(cli, "du -sh")[0]
    assert "UTF-8" in read(cli, "file notes.txt")[0]
    assert read(cli, "cat -n notes.txt") == read(cli, "nl notes.txt")
    assert read(cli, "cat notes.txt | grep -ic north") == ["2"]


def test_recursive_literal_search_and_partial_scans_cannot_save(tree, monkeypatch):
    folder, fs, cli = tree
    (folder / "Report files" / "plan.md").write_bytes(b"One\nNORTH\n")
    listing, proposal = cli.run("grep -rin North .")
    assert "PARTIAL" in listing[0] and proposal is None  # binary tile.jpg
    assert listing[1].splitlines() == [
        "Report files/plan.md:2:NORTH",
        "notes.txt:1:North",
        "notes.txt:3:north",
    ]
    assert "Preview" not in listing[1]
    with pytest.raises(CommandError):
        cli.run("grep -rin North . | save report.txt")
    assert not (folder / "report.txt").exists()
    assert read(cli, "grep -ril North 'Report files'") == ["Report files/plan.md"]
    assert read(cli, "grep -ric North 'Report files'") == [
        "Report files/counts.txt:0",
        "Report files/plan.md:1",
    ]
    monkeypatch.setattr(desktop_cli, "MAX_INSPECTED", 1)
    assert "PARTIAL" in cli.run("grep -r X 'Report files'")[0][0]
    assert not any(name in str(listing) for name in ("OwnerData", "credentials.txt", "owner.txt", ".hidden"))


def test_report_is_new_exact_and_rechecked_before_creation(tree):
    folder, fs, cli = tree
    dest = folder / "Report files" / "Totals.txt"
    cmd = "grep -in north notes.txt | save 'Report files/Totals.txt'"
    lines, plan = cli.run(cmd)
    assert not dest.exists() and plan.text == lines[-1] == "1:North\n3:north\n"
    with pytest.raises(ValueError):
        plan.execute(fs, lambda: False)
    (folder / "notes.txt").write_text("Changed")
    with pytest.raises(ValueError):
        plan.execute(fs, lambda: True)
    assert not dest.exists()
    lines, plan = cli.run("echo 'Result is €437' | save 'Report files/Totals.txt'")
    assert plan.execute(fs, lambda: True)
    assert dest.read_bytes() == lines[-1].encode("utf-8")
    with pytest.raises(ValueError):
        plan.execute(fs, lambda: True)
    assert dest.read_text(encoding="utf-8") == "Result is €437\n"


@pytest.mark.parametrize(
    "line",
    [
        "save local.txt",
        "find ~/",
        "tree -L 99",
        "recent -n 0",
        "tree ../",
        "echo hello | save .private",
        "echo x | save notes.txt",
        "echo x | save test.sh",
        "echo x | save a.txt | sort",
        "echo foo > out.txt",
        "mkdir A | save a.md",
        "echo x | save ../a.md",
        "echo x | save OwnerData/test.md",
        "echo a | save credentials.txt",
        "grep -r secret ../",
        "cat ../report.txt | save allowed.md",
        "cmp .hidden.txt notes.txt",
        "sha256sum credentials.txt",
        "find . -delete",
        "du -a | save notes.txt",
        "echo other; echo again",
        "echo a & echo b",
        "echo a | python",
        "echo a | sudo",
    ],
)
def test_portable_actions_reject_unavailable_and_unsupported_operations(tree, line):
    _, _, cli = tree
    with pytest.raises(ValueError):
        cli.run(line)


@BOTH
def test_command_navigation_inspect_table_and_save_report_only_after_apply(folder, transport):
    async def scenario():
        doc = folder / "trip.csv"
        doc.write_bytes(CSV.encode())
        async with running(folder, transport, write=True) as (_, c, reader, writer):
            root = await view(c, writer)
            assert all(
                f">{label}</a>" in root.text
                for label in ["TREE", "DUPLICATES", "BROWSE", "RECENT FILES", "FILE TYPES", "SEARCH"]
            )
            browse = await view(c, named(root, "BROWSE"))
            table = await view(c, link(browse, "FILE trip.csv"))
            assert "180.10" in table.text
            columns = await view(c, named(table, "TABLE COLUMNS"))
            assert "STATS 2" in columns.text and "estimated cost" in columns.text
            total = await view(c, named(columns, "STATS 2"))
            assert "SUM 437.00" in total.text
            draft = await view(c, named(total, "SAVE REPORT"))
            assert "PREVIEW ONLY" in draft.text and "SUM 437.00" in draft.text
            apply, receipt = plan(draft)
            assert (await c.head(writer + apply)).status_code == 204
            assert not (folder / "Report (2).txt").exists()
            assert (await c.get(reader + apply)).status_code == 404
            answer = await c.get(writer + apply)
            assert answer.json()["saved"]
            assert (await c.get(writer + apply)).json()["code"] == "ALREADY_APPLIED"
            assert (await c.get(writer + receipt)).json()["result"] == answer.json()["result"]
            assert "SUM 437.00" in (folder / "Report (2).txt").read_text(encoding="utf-8")
            assert (folder / "report.txt").read_bytes() == b"Report for the winter project\n"
            assert doc.read_bytes() == CSV.encode()

    asyncio.run(scenario())


@BOTH
def test_top_file_tools_search_links_and_changed_pages(folder, transport):
    async def scenario():
        large = folder / "many.txt"
        large.write_text("".join(f"Row {i:03}\n" for i in range(260)))
        async with running(folder, transport) as (_, c, _, base):
            root = await view(c, base)
            ranked = await view(c, named(root, "LARGEST FILES"))
            detail = await view(c, named(ranked, "INSPECT 1"))
            assert "many.txt" in detail.text
            counts = await view(c, named(detail, "WORD COUNT"))
            assert "260 520 " in counts.text
            output = await view(c, command(base, "nl many.txt"))
            nxt = named(output, "NEXT")
            more = await view(c, nxt)
            assert "Row 259" in more.text
            assert "Row 000" in (await view(c, named(more, "PREV"))).text
            menu = await view(c, named(root, "SEARCH"))
            for d in "437":
                menu = await view(c, named(menu, "DIGIT " + d))
            found = await view(c, named(menu, "SEARCH BOTH"))
            assert "budget 1.txt" in found.text and "line 2" in found.text
            large.write_text("Changed source")
            changed = await view(c, nxt)
            assert "changed" in changed.text and "Row 259" not in changed.text
            fresh = await view(c, named(changed, "RUN AGAIN"))
            assert "Changed source" in fresh.text

    asyncio.run(scenario())


def test_complete_multibyte_paged_output(tree):
    folder, _, cli = tree
    payload = "Übergröße in Köln. " * 1500
    (folder / "large.txt").write_bytes(payload.encode())
    page, _ = cli.run("cat large.txt")
    assert cli.page_count > 1
    text = page[1]
    for i in range(1, cli.page_count):
        result, _ = cli.run("cat large.txt", page=i, expected=cli.stamp)
        text += result[1]
    assert text == payload


@BOTH
def test_directory_choices_are_branch_local_and_keep_review_destinations(folder, transport):
    async def scenario():
        import re
        from urllib.parse import quote

        from pcp.identifiers import generate_nonce

        def at(base, page, text):
            suffix = re.search(r"GET B(/n/[\w-]{16}/b/terminal/at/[\w-]{16}/)\{command\}", page.text)[1]
            return base + suffix + quote(text, safe="")

        (folder / "Files").mkdir()
        (folder / "Facts" / "item.txt").write_bytes(b"First branch\n")
        (folder / "Files" / "item.txt").write_bytes(b"Other branch\n")
        # The fixture already contains report.txt. On case-insensitive
        # volumes Report.txt resolves to it, too.
        original_root = {entry.name for entry in folder.iterdir()}
        original_report = (folder / "report.txt").read_bytes()
        async with running(folder, transport, write=True) as (_, c, reader, writer):
            page = await view(c, writer)
            browse = await view(c, named(page, "BROWSE"))
            a = await view(c, command(writer, "cd Facts"))
            b = await view(c, link(browse, "DIR Files"))
            assert "WORKING DIRECTORY · Facts/" in a.text and "WORKING DIRECTORY · Files/" in b.text
            x, y = await asyncio.gather(
                view(c, at(writer, a, "cat item.txt")), view(c, at(writer, b, "cat item.txt"))
            )
            assert "First branch" in x.text and "Other branch" not in x.text
            assert "Other branch" in y.text and "First branch" not in y.text
            wrong = writer + "/n/" + generate_nonce() + "/b/terminal/at/" + generate_nonce() + "/ls"
            assert (await c.get(wrong)).status_code == 404
            edit = await view(c, named(b, "RUN HERE"))
            for key in ["LETTER p", "LETTER w", "LETTER d", "RUN"]:
                edit = await view(c, named(edit, key))
            assert "Files/" in edit.text and "COMMAND pwd" in edit.text
            review = await view(c, named(x, "SAVE REPORT"))
            assert "Facts/Report.txt" in review.text
            op, receipt = plan(review)
            assert (await c.get(reader + op)).status_code == 404
            assert not (folder / "Facts" / "Report.txt").exists()
            assert (await c.get(writer + op)).json()["saved"]
            assert "Facts/Report.txt" in (await c.get(writer + receipt)).json()["result"]
            assert (folder / "Facts" / "Report.txt").read_bytes() == b"First branch\n"
            assert not (folder / "Files" / "Report.txt").exists()
            assert {entry.name for entry in folder.iterdir()} == original_root
            assert (folder / "report.txt").read_bytes() == original_report
            (folder / "Files").rename(folder / "Earlier")
            (folder / "Files").mkdir()
            (folder / "Files" / "item.txt").write_bytes(b"Wrong version")
            assert (await c.get(at(writer, b, "cat item.txt"))).status_code == 404

    asyncio.run(scenario())


async def by_name(c, page, *steps):
    for step in steps:
        page = await view(c, named(page, step))
    return page


@BOTH
def test_path_keyboard_uses_literal_scoped_files_and_preserves_a_choice_on_resume(folder, transport):
    async def scenario():
        odd = folder / "Facts" / "R&D's costs 3.txt"
        odd.write_bytes(b"Confirmed 2084\nSecond row\n")
        async with running(folder, transport) as (_, c, _, base):
            key = await by_name(c, await view(c, base), "COMMAND LINE")
            assert "START cp" not in key.text and "START mkdir" not in key.text
            cat = await by_name(c, key, "START cat")
            assert "DIR Facts" in cat.text and "report.txt" in cat.text
            assert not any(name in cat.text for name in (".hidden.txt", "credentials.txt", "outside.txt"))
            a, b = await asyncio.gather(by_name(c, cat, "INTO 1", "PICK 2"), by_name(c, cat, "PICK 2"))
            assert "costs 3.txt" in a.text and "report.txt" in b.text
            chosen = await by_name(c, a, "RESUME", "RUN")
            assert "Confirmed 2084" in chosen.text
            assert "Report for the winter project" in (await by_name(c, b, "RUN")).text
            piped = await by_name(c, a, "PIPE wc -l", "RUN")
            assert " | wc -l" in piped.text and "\n2\n" in piped.text
            again = await by_name(c, a, "UNDO")
            assert "COMMAND LINE [cat ]" in again.text
            clear = await by_name(c, again, "CLEAR COMMAND")
            assert "COMMAND LINE []" in clear.text
            odd.write_bytes(b"Changed since selection")
            stale = await by_name(c, a, "RUN")
            assert "COMMAND REJECTED" in stale.text and "Changed since selection" not in stale.text
            current = await by_name(c, again, "INTO 1", "PICK 2", "RUN")
            assert "Changed since selection" in current.text

    asyncio.run(scenario())


@BOTH
def test_two_path_keyboard_commands_and_folder_bound_plans(folder, transport):
    async def scenario():
        (folder / "Facts" / "other.txt").write_bytes(b"Draft 470\nApproved 528\n")
        async with running(folder, transport, write=True) as (_, c, reader, writer):
            key = await by_name(c, await view(c, writer), "COMMAND LINE")
            first = await by_name(c, key, "START diff -u", "INTO 1", "PICK 1")
            diff = await by_name(c, first, "INTO 1", "PICK 2", "RUN")
            assert (
                "Approved 437" in diff.text
                and "Approved 528" in diff.text
                and "COMMAND REJECTED" not in diff.text
            )
            cp = await by_name(c, key, "START cp", "PICK 2")
            assert "DIR Facts" in cp.text
            preview = await by_name(c, cp, "PICK 1", "RUN")
            assert "report.txt → Facts/report.txt" in preview.text
            op, receipt = plan(preview)
            assert not (folder / "Facts" / "report.txt").exists()
            assert (await c.get(reader + op)).status_code == 404
            assert (await c.get(writer + op)).json()["saved"]
            assert (await c.get(writer + receipt)).json()["code"] == "RECEIPT"
            assert (folder / "report.txt").read_bytes() == (folder / "Facts" / "report.txt").read_bytes()

    asyncio.run(scenario())


@BOTH
def test_path_keyboard_paging_and_branch_root(folder, transport):
    async def scenario():
        for i in range(12):
            (folder / "Facts" / f"data_{i:02}.txt").write_bytes(f"Sample {i:02}".encode())
        async with running(folder, transport) as (_, c, _, base):
            key = await by_name(c, await view(c, base), "COMMAND LINE")
            page = await by_name(c, key, "START cd", "PICK 1", "RUN", "RUN HERE", "START cat")
            assert "UP ONE LEVEL" not in page.text and "report.txt" not in page.text
            assert "data_06.txt" in page.text and "data_07.txt" not in page.text
            more = await by_name(c, page, "MORE PATHS")
            assert "data_07.txt" in more.text
            assert "Sample 07" in (await by_name(c, more, "PICK 1", "RUN")).text
            (folder / "Facts" / "another.txt").write_bytes(b"New file")
            prev = await by_name(c, more, "PREVIOUS PATHS")
            assert "Directory changed." in prev.text and "PICK 1" not in prev.text
            reloaded = await by_name(c, prev, "RELOAD PATHS")
            assert "another.txt" in reloaded.text

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("draft", "expected"),
    [
        ("cd ", "folder"),
        ("cat ", "file"),
        ("head -n 5 ", "file"),
        ("cmp ", "first"),
        ("grep -rin needle ", "either"),
        ("grep -in needle ", "file"),
        ("grep -in ", None),
        ("xlsx preview 1 ", "file"),
        ("csv stats 3 ", "file"),
        ("json get /value ", "file"),
        ("xlsx sheets ", "file"),
        ("cat file | sort ", None),
        ("bad ", None),
        ("cat", None),
        ("mkdir ", None),
    ],
)
def test_argument_boundaries(draft, expected):
    assert desktop_cli.path_slot(draft) == expected


def test_picked_names_roundtrip_as_exactly_one_operand():
    for name in ["file 437.md", "Bob's report.txt", "R&D", "Spreadsheet $final", "--help", "ümläut"]:
        arg = desktop_cli.path_argument("cat ", ("Folder", name))
        assert desktop_cli.parse("cat " + arg) == [["cat", f"./Folder/{name}"]]
    for name in ["x|wc", "../escape", ".no", "A*B", "x\\y"]:
        with pytest.raises(CommandError):
            desktop_cli.path_argument("cat ", (name,))
