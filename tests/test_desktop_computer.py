"""Computer sharing with one synthetic root, through loopback and an actual local relay."""

import asyncio
import re
import time
from contextlib import asynccontextmanager, nullcontext
from html import unescape
from itertools import count
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
from test_desktop import assert_handoff, link, relay

from pcp import desktop, desktop_computer, desktop_fs, desktop_metrics

BOTH = pytest.mark.parametrize("transport", ["local", "relay"])
START = {"computer": True, "ttl": 300}


@pytest.fixture
def tree(desktop_tree_dir, monkeypatch):
    root = desktop_tree_dir / "synthetic"
    root.mkdir()

    def locations():
        return {"Demo": root}

    # Install both before constructing the owner. Never enumerate a host drive or user home.
    monkeypatch.setattr(desktop_fs, "local_roots", locations)
    monkeypatch.setattr(desktop, "local_roots", locations)
    monkeypatch.setattr(desktop_fs, "_mounts", lambda: {})
    monkeypatch.setattr(desktop_fs, "_fixed", lambda _: True)
    for metric in ("sample_processes", "sample_system"):
        monkeypatch.setattr(desktop_metrics, metric, lambda *args, **kwargs: pytest.fail("No diagnostics"))
    for name, value in {
        "Projects/Fjord/budget.csv": "line one\nApproved 437 €\nAgain 437 €",
        "Projects/Fjord/road map.md": "Fjord plan\nDraft 470\nApproved 437 €",
        "Archive/Fjord.md": "Approved 437 € outside Projects",
        "Projects/.hidden/budget.csv": "HIDDEN_MARKER 437",
        "Projects/credentials.txt": "EXCLUDED_MARKER 437",
        "Projects/Fjord/markup.txt": '<a href="https://invalid.example/">not a control</a>',
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
    (desktop_tree_dir / "sibling.txt").write_text("SIBLING_MARKER 437", encoding="utf-8")
    return root


@asynccontextmanager
async def running(tree, transport):
    owner = desktop.Desktop(tree.parent / "owner")
    endpoint = relay() if transport == "relay" else nullcontext("local")
    async with (
        endpoint as target,
        owner.listen(),
        httpx.AsyncClient(trust_env=False, follow_redirects=False) as client,
    ):
        await owner.command("set_relay", {"relay": target})
        info = await owner.command("computer_info", {})
        assert info["roots"] == ["Demo"] and info["excluded"]
        session = await owner.command("start", START.copy())
        base = session["url"]
        assert base.startswith("http://127.0.0.1:")
        assert_handoff(owner, session, scope="my shared computer in Freebotter")
        assert session["computer"] and not session.get("terminal")
        assert not session["allow_note"] and not session["liveScreen"]
        assert "TERMINAL" not in session["prompt"]
        yield owner, client, base


def controls(page):
    return [unescape(value) for value in re.findall(r"^OPEN \d+ │ ([^\n<]+)", page.text, re.M)]


def address(base, page, mode, term):
    kind = "Names" if mode == "search" else "Text"
    template = re.search(kind + r": B(/n/[A-Za-z0-9_-]{16}/b/files/" + mode + r"/)\{text\}", page.text)
    assert template, kind
    return base + template[1] + quote(term, safe="")


async def read(client, url):
    assert url.startswith("http://127.0.0.1:")
    page = await client.get(url)
    assert page.status_code == 200
    assert "no-store" in page.headers["cache-control"]
    assert all(value not in page.text for value in ("HIDDEN_MARKER", "EXCLUDED_MARKER", "SIBLING_MARKER"))
    return page


async def follow(client, page, *captions):
    for caption in captions:
        page = await read(client, link(page, caption))
    return page


async def locate(client, page, label):
    # A time-limited scan can return a continuation before its first hit.
    seen = set()
    while label not in controls(page) and "NEXT · continue search" in controls(page):
        assert page.url not in seen
        seen.add(page.url)
        page = await follow(client, page, "NEXT · continue search")
    assert label in controls(page)
    return page


def test_slow_scan_continues_after_an_empty_page(tree, monkeypatch):
    ticks = count(step=0.25)
    monkeypatch.setattr(
        desktop_computer, "time", SimpleNamespace(monotonic=lambda: next(ticks), strftime=time.strftime)
    )

    async def scenario():
        async with running(tree, "local") as (_, client, base):
            root = await read(client, base)
            first = await read(client, address(base, root, "content", "line one"))
            assert "No matches on this page" in first.text and "COVERAGE PARTIAL" in first.text
            result = await locate(client, first, "FILE Demo/Projects/Fjord/budget.csv · line 1")
            assert (
                "1 │ line one" in (await follow(client, result, "FILE Demo/Projects/Fjord/budget.csv")).text
            )

    asyncio.run(scenario())


@BOTH
def test_scoped_name_and_content_reads(tree, transport):
    async def scenario():
        async with running(tree, transport) as (owner, client, base):
            for method, headers in [("HEAD", {}), ("GET", {"Sec-Purpose": "prefetch"})]:
                assert (await client.request(method, base, headers=headers)).status_code == 204
            assert owner.share.reads == 0
            root = await read(client, base)
            assert "READ ONLY" in root.text and str(tree) not in root.text
            assert "TERMINAL" not in root.text and "PROCESSES" not in root.text
            demo = await follow(client, root, "DIR Demo")
            projects = await follow(client, demo, "DIR Projects")
            assert "credentials.txt" not in projects.text and ".hidden" not in projects.text
            full = address(base, root, "search", "fJoRd")
            scoped = address(base, projects, "search", "fJoRd")
            assert full != scoped
            reads = owner.share.reads
            for method, headers in [
                ("HEAD", {}),
                ("GET", {"Purpose": "preview"}),
                ("GET", {"User-Agent": "Slackbot"}),
            ]:
                assert (await client.request(method, scoped, headers=headers)).status_code == 204
            assert owner.share.reads == reads
            broad = await read(client, full)
            assert {"DIR Demo/Projects/Fjord", "FILE Demo/Archive/Fjord.md"} <= set(controls(broad))
            narrow = await read(client, scoped)
            assert "DIR Demo/Projects/Fjord" in controls(narrow) and "Archive" not in narrow.text
            assert controls(await read(client, scoped)) == controls(narrow)
            result = await read(client, address(base, projects, "content", "approved 437 €"))
            assert [label for label in controls(result) if label.startswith("FILE ")] == [
                "FILE Demo/Projects/Fjord/budget.csv · line 2",
                "FILE Demo/Projects/Fjord/road map.md · line 3",
            ]
            assert "Archive" not in result.text
            page = await follow(client, result, "FILE Demo/Projects/Fjord/budget.csv")
            assert "2 │ Approved 437 €" in page.text and "3 │ Again 437 €" in page.text
            assert "DOWNLOAD" not in page.text
            folder = await follow(client, page, "UP")
            markup = await follow(client, folder, "FILE markup.txt")
            assert "&lt;a href=" in markup.text and 'href="https://invalid.example/' not in markup.text
            assert not (await owner.command("state", {}))["memories"]

    asyncio.run(scenario())


@BOTH
def test_link_only_query_resume_undo_and_parallel_branches(tree, transport):
    async def scenario():
        async with running(tree, transport) as (_, client, base):
            start = await follow(client, await read(client, base), "DIR Demo", "DIR Projects", "SEARCH ·")
            assert "SEARCH TEXT" not in controls(start)
            prefix = await follow(client, start, "UPPERCASE", "LETTER F", "LETTER j", "LETTER o")
            assert "QUERY [Fjo]" in prefix.text
            good, bad = await asyncio.gather(
                follow(client, prefix, "LETTER r"), follow(client, prefix, "LETTER x")
            )
            assert "QUERY [Fjor]" in good.text and "QUERY [Fjox]" in bad.text
            undone = await follow(client, bad, "UNDO")
            assert controls(undone) == controls(prefix) and "QUERY [Fjo]" in undone.text
            resumed = await follow(client, good, "RESUME")
            complete = await follow(client, resumed, "LETTER d")
            assert "QUERY [Fjord]" in complete.text
            targets = re.findall(r'href="([^"]+)"', complete.text)
            assert targets and all(
                re.fullmatch(re.escape(base) + r"(?:/[a-zA-Z0-9_-]{16})?(?:/s/[a-zA-Z0-9_-]{16})?", target)
                for target in targets
            )
            matches = await follow(client, complete, "SEARCH NAMES")
            assert "DIR Demo/Projects/Fjord" in controls(matches)
            assert "Archive" not in matches.text
            contents = await follow(client, complete, "SEARCH TEXT")
            assert "FILE Demo/Projects/Fjord/road map.md · line 1" in controls(contents)
            assert "Archive" not in contents.text
            assert "QUERY [Fjord]" in (await follow(client, contents, "EDIT QUERY")).text

    asyncio.run(scenario())


@BOTH
def test_read_boundary_and_untrusted_inputs(tree, transport):
    async def scenario():
        snapshot = {p: p.read_bytes() for p in tree.rglob("*") if p.is_file()}
        async with running(tree, transport) as (owner, client, base):
            root = await read(client, base)
            prefix = address(base, root, "search", "").split("/b/")[0] + "/b/"
            for action, payload in [
                ("review_note", {"draft": "not allowed"}),
                ("save_note", {"review_id": "unapproved"}),
                ("add_memory", {"text": "not allowed"}),
            ]:
                with pytest.raises(ValueError):
                    await owner.command(action, payload)
            for program in [
                "note/add/Wrong",
                "task/add/Wrong",
                "files/read/sibling.txt",
                "files/search/",
                "files/content/%00",
                "files/search/%FF",
                "files/search/%20",
                "files/search/%0A",
                "files/search/" + ("a" * 129),
                "files/search/x/--/note/add/second",
                "files/search/x/--/files/content/437",
                "opt/dry_run/--/files/search/x",
            ]:
                response = await client.get(prefix + program)
                assert 400 <= response.status_code < 500 and response.status_code != 429
            legitimate = address(base, root, "search", "budget.csv")
            for path in ["/%2e%2e/sibling.txt", "/read/sibling.txt", "/notes", "/write", "/unknown"]:
                failed = await client.get(base + path)
                assert 400 <= failed.status_code < 500 and "SIBLING_MARKER" not in failed.text
            assert (await client.post(legitimate, json={"path": "sibling.txt"})).status_code == 405
            assert (await client.request("GET", legitimate, content=b"payload")).status_code == 400
            assert (await client.get(legitimate + "?path=ignored")).status_code == 400
            forged = legitimate.replace(legitimate.split("/n/")[1][:16], "0" * 16)
            assert (await client.get(forged)).status_code == 404
            literal = await read(client, address(base, root, "content", "../sibling.txt"))
            assert "No matches" in literal.text
            assert "FILE Demo/Projects/Fjord/budget.csv" in controls(await read(client, legitimate))
            assert not (await owner.command("state", {}))["memories"]
            assert snapshot == {p: p.read_bytes() for p in tree.rglob("*") if p.is_file()}

    asyncio.run(scenario())


@BOTH
def test_revoke_reissue_and_expire_search_handles(tree, transport):
    async def scenario():
        async with running(tree, transport) as (owner, client, base):
            root = await read(client, base)
            query = await follow(client, root, "SEARCH ·", "NUMBERS", "DIGIT 4", "DIGIT 3", "DIGIT 7")
            results = await follow(client, query, "SEARCH TEXT")
            target = link(results, "FILE Demo/Projects/Fjord/budget.csv")
            template = address(base, root, "search", "Fjord")
            old = [base, link(query, "RESUME"), target, template]
            assert await owner.command("stop", {})
            for path in old:
                assert (await client.get(path)).status_code == 404
            fresh = (await owner.command("start", START.copy()))["url"]
            assert fresh != base
            await read(client, fresh)
            for path in old[1:]:
                assert (await client.get(fresh + path[len(base) :])).status_code == 404
            owner.share.deadline = time.monotonic() - 1
            assert (await owner.command("state", {"brief": True}))["session"] is None
            assert (await client.get(fresh)).status_code == 404

    asyncio.run(scenario())


def test_computer_requires_its_own_five_minute_grant(tree):
    async def scenario():
        owner = desktop.Desktop(tree.parent / "owner")
        async with owner.listen():
            await owner.command("set_relay", {"relay": "local"})
            visible = await owner.command("add_memory", {"text": "ordinary memory"})
            for extra in [
                {"allow_note": True},
                {"terminal": True},
                {"memories": [visible]},
                {"files": ["sample"]},
                {"screen": "unselected"},
                {"computer": 1},
                {"ttl": 3600},
                {"ttl": True},
            ]:
                with pytest.raises(ValueError):
                    await owner.command("start", START | extra)
                assert owner.share is None
            assert all(grant.revoked for grant in owner.data._store.list_grants())

    asyncio.run(scenario())


@BOTH
def test_file_and_diagnostic_handles_cannot_cross_grants(tree, transport):
    async def scenario():
        async with running(tree, transport) as (owner, client, base):
            root = await read(client, base)
            directory = link(root, "DIR Demo")
            search = address(base, root, "search", "budget.csv")
            file = link(
                await follow(client, root, "DIR Demo", "DIR Projects", "DIR Fjord"), "FILE budget.csv"
            )
            await owner.command("stop", {})
            terminal = (await owner.command("start", {"terminal": True, "ttl": 300}))["url"]
            menu = await read(client, terminal)
            diagnostic = link(menu, "PROCESSES")
            for entry in (directory, search, file):
                result = await client.get(terminal + entry[len(base) :])
                assert result.status_code == 404 and "437" not in result.text
            await owner.command("stop", {})
            await owner.command("computer_info", {})
            writer = (await owner.command("start", START | {"write": True}))["prompt"].splitlines()[-1]
            assert "TERMINAL" not in (await read(client, writer)).text
            assert (await client.get(writer + diagnostic[len(terminal) :])).status_code == 404

    asyncio.run(scenario())


@BOTH
def test_search_utf8_limits_and_live_file_replacement(tree, transport):
    async def scenario():
        path = tree / "Projects" / "Fjord" / "road map.md"
        path.write_text("Überblick\n" + ("é" * 64), encoding="utf-8")
        async with running(tree, transport) as (owner, client, base):
            root = await read(client, base)
            label = "FILE Demo/Projects/Fjord/road map.md"
            exact = address(base, root, "content", "é" * 64)
            result = await locate(client, await read(client, exact), label + " · line 2")
            assert (await client.get(exact + "x")).status_code == 404
            assert "é" * 64 not in str((await owner.command("state", {"brief": True}))["session"]["activity"])
            decomposed = address(base, root, "content", "U\u0308BERBLICK")
            await locate(client, await read(client, decomposed), label + " · line 1")
            old = link(result, label)
            path.write_text("New data", encoding="utf-8")
            assert (await client.get(old)).status_code == 404
            cached = await read(client, str(result.url))
            assert label not in cached.text and "COVERAGE PARTIAL" in cached.text
            updated = await follow(client, cached, "SEARCH AGAIN")
            assert label not in updated.text and "No matches" in updated.text
            fresh = await locate(
                client, await read(client, address(base, root, "content", "New data")), label + " · line 1"
            )
            assert "New data" in (await follow(client, fresh, label)).text

    asyncio.run(scenario())


@BOTH
def test_paging_replay_and_live_changes(tree, transport):
    async def scenario():
        folder = tree / "Batch"
        folder.mkdir()
        for index in range(45):
            (folder / f"Item-{index:02}.txt").write_text("data", encoding="utf-8")
        async with running(tree, transport) as (_, client, base):
            root = await read(client, base)
            first = await follow(client, root, "DIR Demo", "DIR Batch")
            assert "FILE Item-00.txt" in controls(first) and "FILE Item-44.txt" not in controls(first)
            last_url = link(first, "NEXT")
            assert "FILE Item-44.txt" in controls(await read(client, last_url))
            address_1 = address(base, first, "search", "item-")
            matches = await read(client, address_1)
            assert "COVERAGE PARTIAL" in matches.text
            second = await follow(client, matches, "NEXT")
            assert controls(await read(client, address_1)) == controls(matches)
            assert controls(await follow(client, second, "PREV")) == controls(matches)
            assert controls(await follow(client, matches, "NEXT")) == controls(second)
            third = await follow(client, second, "NEXT")
            files = [
                name
                for page in [matches, second, third]
                for name in controls(page)
                if name.startswith("FILE ")
            ]
            assert files == [f"FILE Demo/Batch/Item-{index:02}.txt" for index in range(45)]
            assert "COVERAGE COMPLETE" in third.text
            (folder / "Item-001-new.txt").write_text("new", encoding="utf-8")
            assert "Directory changed" in (await read(client, last_url)).text
            assert "Item-001-new.txt" not in (await read(client, address_1)).text
            assert "Item-001-new.txt" in (await follow(client, matches, "SEARCH AGAIN")).text

    asyncio.run(scenario())


def test_legacy_relay_uses_only_offered_read_links(tree, monkeypatch):
    from pcp import desktop_relay

    # A previous relay only selects pcp-desktop.v1 from the offered protocols.
    monkeypatch.setattr(desktop_relay, "SEARCH_PROTOCOL", "unsupported")

    async def scenario():
        async with running(tree, "relay") as (owner, client, base):
            root = await read(client, base)
            assert not owner.share.computer.direct
            assert "B/n/" not in root.text
            address = base + "/n/" + "A" * 16 + "/b/files/search/Fjord"
            assert (await client.get(address)).status_code == 404
            menu = await follow(client, root, "SEARCH ·", "NUMBERS", "DIGIT 4", "DIGIT 3", "DIGIT 7")
            assert "B/n/" not in menu.text
            results = await follow(client, menu, "SEARCH TEXT")
            assert "FILE Demo/Projects/Fjord/budget.csv · line 2" in controls(results)
            assert "437 €" in (await follow(client, results, "FILE Demo/Projects/Fjord/budget.csv")).text

    asyncio.run(scenario())


@BOTH
def test_search_opens_at_matching_line(tree, transport):
    (tree / "Long.md").write_text("ordinary line\n" * 680 + "Decision taken.", encoding="utf-8")

    async def scenario():
        async with running(tree, transport) as (_, client, base):
            root = await read(client, base)
            result = await read(client, address(base, root, "content", "DECISION"))
            page = await follow(client, result, "FILE Demo/Long.md · line 681")
            assert "681 │ Decision taken." in page.text
            assert "301 │ ordinary line" in (await follow(client, page, "PREV")).text

    asyncio.run(scenario())


def test_computer_grant_stays_with_reviewed_drives(tree, monkeypatch):
    async def scenario():
        owner = desktop.Desktop(tree.parent / "owner")
        async with owner.listen(), httpx.AsyncClient(trust_env=False) as client:
            await owner.command("set_relay", {"relay": "local"})
            assert (await owner.command("computer_info", {}))["roots"] == ["Demo"]
            added = tree.parent / "Later"
            added.mkdir()
            monkeypatch.setattr(desktop, "local_roots", lambda: {"Demo": tree, "Added": added})
            session = await owner.command("start", START.copy())
            root = await read(client, session["url"])
            assert "DIR Demo" in controls(root)
            assert "DIR Added" not in controls(root)

    asyncio.run(scenario())


@BOTH
@pytest.mark.parametrize("media", ["text/html", "text/markdown"])
def test_explicit_folder_listing_revisits_and_recovers_without_disclosing_more(
    tree, transport, media, monkeypatch
):
    folder = tree / "Desktop"
    folder.mkdir()
    (folder / "freebotter").mkdir()
    (folder / "freebotter" / "nested.txt").write_text("NOT_IN_THIS_LISTING")
    names = [
        "draft & result.txt",
        "März 1.txt",
        "notes #2.md",
        "Demo 42.pdf",
        "Trip.jpg",
        "quote 2.csv",
        "idea.txt",
        "report 4000.md",
    ]
    for name in names:
        (folder / name).write_text("UNREQUESTED CONTENT")
    empty = tree / "Empty"
    empty.mkdir()
    blocked = tree / "Unavailable"
    blocked.mkdir()
    children = desktop_fs.SafeFS.children

    def inspect(self, entry, *, limit):
        if entry.name == "Unavailable":
            raise ValueError("private reason")
        return children(self, entry, limit=limit)

    monkeypatch.setattr(desktop_fs.SafeFS, "children", inspect)

    async def scenario():
        async with running(tree, transport) as (owner, client, base):
            client.headers["accept"] = media

            def nav(page, label):
                if media == "text/html":
                    return link(page, label)
                row = re.search(r"^    OPEN (\d+) │ " + re.escape(label), page.text, re.M)
                return re.search(rf"^- OPEN {row[1]} <([^>]+)>$", page.text, re.M)[1]

            def refresh(page):
                return re.search(
                    r'<a href="([^"]+)">REFRESH</a>' if media == "text/html" else r"^- REFRESH <([^>]+)>$",
                    page.text,
                    re.M,
                )[1]

            root = await read(client, base)
            assert "Do not browse or search yet" in root.text
            assert "Search across these locations or open" not in root.text
            home = await read(client, nav(root, "DIR Demo"))
            target = nav(home, "DIR Desktop")
            listing = await read(client, target)
            assert "1 folder · 8 files" in listing.text
            for name in names:
                assert name in unescape(listing.text)
                assert name not in listing.text.split("VIEW</h2>" if media == "text/html" else "## VIEW")[0]
            assert "NOT_IN_THIS_LISTING" not in listing.text and "UNREQUESTED CONTENT" not in listing.text
            assert "exact visible DIR and FILE names" in listing.text
            assert "earlier evidence" in listing.text
            assert "0 folders · 0 files" in (await read(client, nav(home, "DIR Empty"))).text
            denied = await client.get(nav(home, "DIR Unavailable"))
            assert denied.status_code == 404 and "private reason" not in denied.text
            assert "Unavailable · Demo/Unavailable" in owner.share.computer.activity[0]
            (folder / "New.txt").write_text("PRIVATE LATER CONTENT")
            assert "New.txt" in (await read(client, refresh(listing))).text
            again = await read(client, refresh(home))
            new = nav(again, "DIR Desktop")
            assert new != target and new.split("/s/")[0] == target.split("/s/")[0]
            for url in (new, target):
                page = await read(client, url)
                assert "New.txt" in page.text and "PRIVATE LATER CONTENT" not in page.text
            await owner.command("stop", {})
            assert (await client.get(new)).status_code == 404
            assert (await client.get(target)).status_code == 404

    asyncio.run(scenario())


@BOTH
def test_directory_delayed_by_the_os_does_not_block_independent_listings(tree, transport, monkeypatch):
    from threading import Event

    started, release = Event(), Event()
    children = desktop_fs.SafeFS.children

    def delayed(self, entry, *, limit):
        if entry.name == "Music":
            started.set()
            if not release.wait(10):
                raise ValueError("Timed out in fixture")
        return children(self, entry, limit=limit)

    for name in ("Desktop", "Music", "Downloads"):
        directory = tree / name
        directory.mkdir()
        (directory / (name + "-only.txt")).write_bytes(b"UNREQUESTED CONTENT")
    monkeypatch.setattr(desktop_fs.SafeFS, "children", delayed)

    async def scenario():
        async with running(tree, transport) as (owner, client, base):
            home = await follow(client, await read(client, base), "DIR Demo")
            slow = asyncio.create_task(read(client, link(home, "DIR Music")))
            siblings = []
            try:
                assert await asyncio.to_thread(started.wait, 3)
                for name in ("Desktop", "Downloads", "Desktop", "Downloads", "Desktop", "Downloads"):
                    siblings.append(asyncio.create_task(read(client, link(home, "DIR " + name))))
                completed, _ = await asyncio.wait(siblings, timeout=1.75)
                assert len(completed) == len(siblings)
                assert not slow.done()
                known = {}
                for i, job in enumerate(siblings):
                    page = job.result()
                    name = "Downloads" if i % 2 else "Desktop"
                    assert name + "-only.txt" in page.text and "UNREQUESTED CONTENT" not in page.text
                    target = link(page, "FILE " + name + "-only.txt").split("/s/")[0]
                    template = address(base, page, "search", "only")
                    assert known.setdefault(name, (target, template)) == (target, template)
            finally:
                release.set()
                results = await asyncio.gather(slow, *siblings, return_exceptions=True)
            assert "Music-only.txt" in results[0].text
            assert "Desktop-only.txt" in (await follow(client, home, "DIR Desktop")).text
            assert owner.share.live()

    asyncio.run(scenario())
