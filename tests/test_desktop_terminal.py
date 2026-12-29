"""Desktop diagnostics through two loopback transports, using only synthetic observations."""

import asyncio
import os
import re
import subprocess
import time
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from html import unescape
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from test_desktop import link, relay
from test_desktop_relay import fetch

from pcp import desktop, desktop_fs, desktop_metrics, desktop_relay
from pcp.desktop_computer import Diagnostics
from pcp.identifiers import generate_cap, generate_nonce, hash_cap

BOTH = pytest.mark.parametrize("transport", ["local", "relay"])
START = {"terminal": True, "ttl": 300}
MIB = 1024**2
STAMP = 1_798_000_000


def processes(number):
    rows = []
    first = ("ZincBurst" if number == 1 else "NewBurst", "AmberIdle", "CacheHeap", "LongestRun", "FJ7Build")
    for i in range(31):
        rows.append(
            desktop_metrics.ProcessInfo(
                pid=65000 + i,
                created=STAMP - 200000 + i + (number if i == 0 else 0),
                name=first[i] if i < len(first) else f"Worker{i:02}",
                rss=(4096 if i == 2 else 32 + i + number) * MIB,
                cpu_percent=93.0 if i == 0 else float(i + number),
                elapsed=100000 if i == 3 else 60 + i,
                threads=7,
                status="running",
            )
        )
    return desktop_metrics.ProcessSample(
        timestamp=STAMP + number, interval=0.25, rows=tuple(rows), skipped=0, truncated=False, available=True
    )


@pytest.fixture
def samples(desktop_tree_dir, monkeypatch):
    folder = desktop_tree_dir / "synthetic"
    folder.mkdir()
    (folder / "unshared.md").write_text("PRIVATE_MARKER", encoding="utf-8")
    expected = {"Demo": folder}
    # Install every provider before creating the owner. Never inspect a user's drives or processes.
    monkeypatch.setattr(desktop, "local_roots", lambda: expected.copy())
    monkeypatch.setattr(desktop_fs, "local_roots", lambda: expected.copy())
    monkeypatch.setattr(desktop_fs, "_mounts", lambda: {})
    monkeypatch.setattr(desktop_fs, "_fixed", lambda _: True)
    for name in ("children", "read", "write", "mkdir"):
        denied = Mock(side_effect=AssertionError("Terminal has no file access"))
        monkeypatch.setattr(desktop_fs.SafeFS, name, denied)

    def system(roots, live=None):
        assert roots == expected
        if live:
            assert live()
        n = system_call.call_count
        return desktop_metrics.SystemSample(
            timestamp=STAMP + n,
            interval=0.25,
            os_family="Synthetic",
            os_release="1.2",
            architecture="fixture",
            uptime=7200 + n,
            cpu_percent=41.0 + n,
            cpu_count=2,
            per_cpu=(32.0 + n, 50.0 + n),
            ram_total=8192 * MIB,
            ram_used=3072 * MIB,
            ram_available=5120 * MIB,
            swap_total=None,
            swap_used=None,
            swap_free=None,
            drives=(desktop_metrics.Drive("Demo", 120 * MIB, 40 * MIB, 80 * MIB),),
            battery_percent=None,
            charging=None,
            battery_seconds=None,
            bytes_sent=123 * MIB,
            bytes_recv=456 * MIB,
            send_rate=None,
            recv_rate=None,
        )

    system_call = Mock(side_effect=system)
    process_call = Mock(side_effect=lambda live=None: processes(process_call.call_count))
    monkeypatch.setattr(desktop_metrics, "sample_system", system_call)
    monkeypatch.setattr(desktop_metrics, "sample_processes", process_call)
    return system_call, process_call


@asynccontextmanager
async def running(folder, transport):
    owner = desktop.Desktop(folder / "owner")
    endpoint = relay() if transport == "relay" else nullcontext("local")
    async with (
        endpoint as target,
        owner.listen(),
        httpx.AsyncClient(trust_env=False, follow_redirects=False) as client,
    ):
        await owner.command("set_relay", {"relay": target})
        state = await owner.command("start", START.copy())
        assert state["terminal"] and not state.get("computer")
        assert not state["write"] and not state["allow_note"] and not state["liveScreen"]
        assert not owner.share.terminal.direct and owner.share.computer is None
        base = state["prompt"].splitlines()[-1]
        assert base.startswith("http://127.0.0.1:") and base == state["url"]
        if transport == "relay":
            assert "/desk/v2/" in base
        root = await get(client, base)
        assert "PROCESSES" in root.text and "OVERVIEW" in root.text
        yield owner, client, base, root


def inspect_names(page):
    return [unescape(value) for value in re.findall(r"^OPEN \d+ │ INSPECT \d+ · ([^\n<]+)", page.text, re.M)]


async def get(client, address):
    assert address.startswith("http://127.0.0.1:")
    page = await client.get(address)
    assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
    assert "PCP TERMINAL · READ ONLY" in page.text
    for secret in (
        "TARGET ",
        "WRITE ENABLED",
        "/note/add/",
        "COMPOSE",
        "NONCE:",
        "/files/",
        "DIR Demo",
        "unshared.md",
        "PRIVATE_MARKER",
    ):
        assert secret not in page.text
    for url in re.findall(r'href="([^"]+)"', page.text):
        assert re.fullmatch(
            r"http://127\.0\.0\.1:\d+/(?:desk/v2/)?[a-zA-Z0-9_-]{22}(?:/[a-zA-Z0-9_-]{16})?(?:/s/[a-zA-Z0-9_-]{16})?",
            url,
        )
    return page


async def follow(client, page, *steps):
    for label in steps:
        page = await get(client, link(page, label))
    return page


def test_terminal_requires_its_own_read_only_five_minute_grant(desktop_tree_dir, samples):
    async def scenario():
        owner = desktop.Desktop(desktop_tree_dir / "owner")
        async with owner.listen():
            await owner.command("set_relay", {"relay": "local"})
            note = await owner.command("add_memory", {"text": "Private test note"})
            for extra in (
                {"write": True},
                {"write": False},
                {"allow_note": True},
                {"computer": True},
                {"project_id": "unshared"},
                {"files": ["unshared.md"]},
                {"screen": "unselected"},
                {"memories": [note]},
                {"ttl": 3600},
                {"ttl": True},
                {"terminal": 1},
            ):
                with pytest.raises(ValueError):
                    await owner.command("start", START | extra)
                assert owner.share is None
            with pytest.raises(ValueError):
                await owner.command("preview", START.copy())
            assert not any(provider.called for provider in samples)
            assert all(grant.revoked for grant in owner.data._store.list_grants())

    asyncio.run(scenario())


def test_diagnostics_reject_search_and_revalidate_storage_roots(desktop_tree_dir, samples):
    system, proc = samples
    fs = desktop_fs.SafeFS(desktop.local_roots(), desktop_tree_dir / "owner")
    diagnostics = Diagnostics(fs)
    assert not diagnostics.direct
    menu = diagnostics.view("root", lambda: True)
    assert diagnostics.write_target("root") is None
    for offered in menu["links"]:
        assert diagnostics.write_target(offered["node"]) is None
    diagnostics.direct = True
    with pytest.raises(ValueError):
        diagnostics.view("root", lambda: True, (generate_nonce(), "files/find/unshared.md"))
    with pytest.raises(ValueError):
        diagnostics.view(generate_nonce(), lambda: True)
    storage = next(item["node"] for item in menu["links"] if item["label"].startswith("STORAGE"))
    with pytest.raises(ValueError):
        diagnostics.view(storage, lambda: False)
    assert not system.called and not proc.called
    # A replacement at the same path must not inherit the previous root's permission.
    path = fs.roots["Demo"]
    path.rename(path.with_name("Original"))
    path.mkdir()
    system.side_effect = None
    system.return_value = desktop_metrics.SystemSample(timestamp=STAMP, interval=0.25, drives=())
    diagnostics.view(storage, lambda: True)
    assert system.call_args.args[0] == {}


def test_legacy_computer_peer_diagnostic_page_cannot_advertise_writes():
    # Earlier desktops can send a diagnostic subpage under a writable computer grant.
    origin = "http://127.0.0.1:1234"
    key = generate_cap()
    protocols = [desktop_relay.SEARCH_PROTOCOL, desktop_relay.PROTOCOL]
    with (
        TestClient(desktop_relay.desktop_relay(origin), base_url=origin) as client,
        client.websocket_connect(desktop_relay.SESSION_CONNECT, subprotocols=protocols) as ws,
    ):
        ws.send_json({"t": "open", "ttl": 300, "verifier": hash_cap(key)})
        assert ws.receive_json()["transport"] == "pcp-session"
        root = fetch(
            client,
            ws,
            origin + desktop_relay.SESSION_PREFIX + "/" + key,
            {
                "lines": ["LIVE · Computer"],
                "links": [{"node": "menu", "label": "TERMINAL · read-only diagnostics"}],
            },
        )
        assert "ACCESS WRITE ENABLED" in root.text
        menu = fetch(
            client,
            ws,
            link(root, "TERMINAL"),
            {
                "lines": ["PCP TERMINAL · READ ONLY · TERMINAL"],
                "links": [{"node": "cpu", "label": "CPU · total and per-core usage"}],
            },
            node="menu",
        )
        assert "ACCESS READ ONLY" in menu.text and ">CPU</a>" in menu.text
        for token in ("NONCE:", "WRITE ENABLED", "COMPOSE", "/note/add/", "/files/"):
            assert token not in menu.text


@BOTH
def test_overview_and_missing_observations(desktop_tree_dir, samples, transport):
    async def scenario():
        system, proc = samples
        async with running(desktop_tree_dir, transport) as (owner, client, _, root):
            overview = await follow(client, root, "OVERVIEW")
            assert "OS · Synthetic 1.2 fixture" in overview.text and "SAMPLE 1" in overview.text
            for name in ("CPU", "MEMORY", "STORAGE", "BATTERY", "NETWORK", "UPTIME"):
                page = await follow(client, overview, name)
                assert "SAMPLE" in page.text and "None" not in page.text
                assert str(desktop_tree_dir) not in page.text
                if name == "STORAGE":
                    assert "Demo" in page.text
                elif name == "BATTERY":
                    assert "unavailable" in page.text.lower()
                elif name == "NETWORK":
                    assert "123" in page.text and "456" in page.text
                    assert "Received · unavailable" in page.text
                elif name == "MEMORY":
                    assert "8.0 GiB" in page.text and "Swap free · unavailable" in page.text
                elif name == "CPU":
                    assert "CPU 1 · 33.0%" in page.text and "CPU 2 · 51.0%" in page.text
                elif name == "UPTIME":
                    assert "02:00:01" in page.text
            assert system.call_count == 1 and not proc.called
            comparison = await follow(client, overview, "COMPARE")
            assert "Compared with SAMPLE 1" in comparison.text and "43.0% (+1.0 pp)" in comparison.text
            activity = (await owner.command("state", {"brief": True}))["session"]["activity"]
            assert any("Diagnostics ·" in item for item in activity)

    asyncio.run(scenario())


@BOTH
def test_process_order_inspection_and_pages(desktop_tree_dir, samples, transport):
    async def scenario():
        _, proc = samples
        async with running(desktop_tree_dir, transport) as (_, client, _, root):
            page = await follow(client, root, "PROCESSES")
            assert len(inspect_names(page)) == 10 and inspect_names(page)[0] == "ZincBurst"
            detail = await follow(client, page, "INSPECT 1 ·")
            assert "Process · ZincBurst" in detail.text and "Threads · 7" in detail.text
            assert "65000" not in detail.text.split("</pre>")[0]
            orders = await asyncio.gather(
                *(follow(client, page, "SORT " + key) for key in ("CPU", "MEMORY", "NAME", "RUNTIME"))
            )
            assert [inspect_names(p)[0] for p in orders] == [
                "ZincBurst",
                "CacheHeap",
                "AmberIdle",
                "LongestRun",
            ]
            top = await follow(client, page, "TOP 25")
            all_rows = await follow(client, page, "SHOW ALL")
            assert len(inspect_names(top)) == 25 and inspect_names(top) == inspect_names(all_rows)
            last = await follow(client, all_rows, "NEXT")
            assert len(inspect_names(last)) == 6 and len(set(inspect_names(last) + inspect_names(top))) == 31
            assert inspect_names(await follow(client, last, "PREV")) == inspect_names(all_rows)
            assert inspect_names(await follow(client, top, "TOP 10")) == inspect_names(page)
            assert proc.call_count == 1

    asyncio.run(scenario())


@BOTH
def test_filter_branches_and_undo_do_not_resample(desktop_tree_dir, samples, transport):
    async def scenario():
        _, proc = samples
        async with running(desktop_tree_dir, transport) as (owner, client, _, root):
            page = await follow(client, root, "PROCESSES")
            prefix = await follow(client, page, "FILTER", "LETTER f", "LETTER j")
            good, bad = await asyncio.gather(
                follow(client, prefix, "DIGIT 7"), follow(client, prefix, "DIGIT 8")
            )
            fixed = await follow(client, bad, "UNDO", "DIGIT 7")
            assert inspect_names(await follow(client, bad, "APPLY FILTER")) == []
            for branch in [fixed, good]:
                one = await follow(client, branch, "APPLY FILTER")
                assert inspect_names(one) == ["FJ7Build"]
            restored = await follow(client, one, "CLEAR FILTER")
            assert inspect_names(restored) == inspect_names(page)
            assert proc.call_count == 1
            activity = (await owner.command("state", {"brief": True}))["session"]["activity"]
            assert not any(token in str(activity).lower() for token in ("fj7", "fj8", "zincburst"))

    asyncio.run(scenario())


@BOTH
def test_new_sample_and_comparison_preserve_original(desktop_tree_dir, samples, transport):
    async def scenario():
        _, proc = samples
        async with running(desktop_tree_dir, transport) as (_, client, _, root):
            before = await follow(client, root, "PROCESSES")
            current = await follow(client, before, "SAMPLE AGAIN")
            assert inspect_names(before)[0] == "ZincBurst" and inspect_names(current)[0] == "NewBurst"
            compare = await follow(client, before, "COMPARE")
            assert "Compared with SAMPLE 1" in compare.text and "SAMPLE 3" in compare.text
            assert "Worker30 │ 33.0% (+2.0 pp) │ 65.0 MiB (+2.0 MiB)" in compare.text
            assert "NewBurst │ 93.0% │" in compare.text
            assert proc.call_count == 3
            replay = await get(client, str(before.url))
            assert inspect_names(replay) == inspect_names(before) and proc.call_count == 3
            # The same PID now belongs to a new process. Inspection must not transfer to it.
            changed = await follow(client, before, "INSPECT 1 ·", "COMPARE")
            assert "no longer in the sample" in changed.text and "NewBurst" not in changed.text

    asyncio.run(scenario())


@BOTH
def test_unavailable_process_fields_do_not_invent_values(desktop_tree_dir, samples, transport):
    async def scenario():
        _, proc = samples
        one = processes(1)
        row = replace(
            one.rows[0], name="Worker <demo>", cpu_percent=None, threads=None, created=None, rss=None
        )
        partial = replace(one, rows=(row,), skipped=2, truncated=True)
        proc.side_effect = [partial, replace(partial, available=False, rows=())]
        async with running(desktop_tree_dir, transport) as (_, client, _, root):
            page = await follow(client, root, "PROCESSES")
            assert "COVERAGE PARTIAL" in page.text and "2 inaccessible" in page.text
            assert "Worker &lt;demo&gt; │ unavailable │ unavailable" in page.text
            assert not inspect_names(page)
            failed = await follow(client, page, "SAMPLE AGAIN")
            assert "Process information unavailable" in failed.text and not inspect_names(failed)

    asyncio.run(scenario())


@BOTH
def test_read_only_including_forged_links_and_session_end(desktop_tree_dir, samples, transport, monkeypatch):
    async def scenario():
        system, proc = samples
        async with running(desktop_tree_dir, transport) as (owner, client, base, root):
            for action, payload in (
                ("review_note", {"draft": "invalid"}),
                ("save_note", {"review_id": "invalid"}),
                ("add_memory", {"text": "invalid"}),
            ):
                with pytest.raises(ValueError):
                    await owner.command(action, payload)
            assert not system.called and not proc.called
            for method, headers in [
                ("HEAD", {}),
                ("GET", {"Purpose": "preview"}),
                ("GET", {"Sec-Purpose": "prefetch"}),
            ]:
                assert (await client.request(method, base, headers=headers)).status_code == 204
            assert not system.called and not proc.called
            route = link(root, "PROCESSES")
            assert (await client.head(route)).status_code == 204
            assert (await client.get(route, headers={"User-Agent": "Slackbot"})).status_code == 204
            assert not proc.called
            rows = await get(client, route)
            assert link(rows, "TERMINAL") == base
            inspected = link(rows, "INSPECT 1 ·")
            await get(client, inspected)
            with monkeypatch.context() as patch:
                for obj, attr in [(os, "system"), (subprocess, "Popen")]:
                    patch.setattr(obj, attr, Mock(side_effect=AssertionError("No subprocess allowed")))
                for url in (
                    base + "/terminal",
                    base + "/terminal/run",
                    base + "/n/" + generate_nonce() + "/b/terminal/run/test",
                    base + "/n/" + generate_nonce() + "/b/note/add/test",
                    base + "/n/" + generate_nonce() + "/b/files/find/unshared.md",
                    base + "/n/" + generate_nonce() + "/b/files/search/unshared.md",
                    base + "/n/" + generate_nonce() + "/b/files/content/PRIVATE_MARKER",
                    base + "/n/" + generate_nonce() + "/b/files/clear/" + generate_cap(),
                    base + "/read/unshared.md",
                    base + "/write/" + generate_nonce(),
                    base + "/write",
                    base + "/shell",
                ):
                    result = await client.get(url)
                    assert 400 <= result.status_code < 500 and result.status_code != 429
                    assert "PRIVATE_MARKER" not in result.text
                assert (await client.post(route, json={"command": "synthetic"})).status_code == 405
                assert not os.system.called and not subprocess.Popen.called
            assert not owner.data.memories() and owner.share.public().get("writes", 0) == 0
            assert await owner.command("stop", {})
            assert (await client.get(inspected)).status_code == 404
            note = await owner.command("add_memory", {"text": "Ordinary synthetic note"})
            ordinary = (await owner.command("start", {"memories": [note], "ttl": 300}))["url"]
            assert ordinary.startswith("http://127.0.0.1:")
            assert "TERMINAL" not in (await client.get(ordinary)).text
            assert (await client.get(ordinary + route[len(base) :])).status_code == 404
            assert await owner.command("stop", {})
            fresh = (await owner.command("start", START.copy()))["url"]
            assert fresh.startswith("http://127.0.0.1:")
            again = link(await get(client, fresh), "PROCESSES")
            counts = system.call_count, proc.call_count
            owner.share.deadline = time.monotonic() - 1
            assert (await owner.command("state", {"brief": True}))["session"] is None
            assert (await client.get(again)).status_code == 404
            assert counts == (system.call_count, proc.call_count)

    asyncio.run(scenario())


@BOTH
def test_terminal_links_and_expired_sample_recovery(desktop_tree_dir, samples, transport):
    async def scenario():
        system, proc = samples
        async with running(desktop_tree_dir, transport) as (_, client, _, root):
            cpu = link(root, "CPU")
            first = await get(client, cpu)
            memory = link(first, "MEMORY")
            md = await client.get(cpu, headers={"Accept": "text/markdown"})
            assert "- COMPARE <" in md.text and "- SAMPLE AGAIN <" in md.text
            assert "WRITE ENABLED" not in md.text and "SAMPLE 1" in md.text
            assert system.call_count == 1 and not proc.called
            current = first
            for _ in range(8):
                current = await follow(client, current, "SAMPLE AGAIN")
            assert "SAMPLE 9" in current.text and system.call_count == 9
            expired = await get(client, memory)
            assert "Sample expired" in expired.text and "RAM used" not in expired.text
            after = await follow(client, expired, "SAMPLE AGAIN")
            assert "SAMPLE 10" in after.text and "RAM used" in after.text

    asyncio.run(scenario())


@BOTH
def test_quick_check_and_measurement_trail_reuse_only_their_own_samples(desktop_tree_dir, samples, transport):
    async def scenario():
        system, proc = samples
        async with running(desktop_tree_dir, transport) as (_, client, _, root):
            first = link(root, "QUICK CHECK")
            assert (await client.head(first)).status_code == 204
            assert not proc.called and not system.called
            quick = await get(client, first)
            assert "SYSTEM SAMPLE 1" in quick.text and "PROCESS SAMPLE 2" in quick.text
            assert "TOP CPU" in quick.text and "ZincBurst" in quick.text and "CacheHeap" in quick.text
            assert "65000" not in quick.text.split("</pre>")[0]
            assert "SAMPLE 2" in (await follow(client, quick, "PROCESSES")).text
            before = await follow(client, quick, "OVERVIEW")
            assert "SAMPLE 1" in before.text and proc.call_count == system.call_count == 1
            changed = await follow(client, quick, "COMPARE PROCESSES")
            assert "1 newly observed" in changed.text and "1 no longer observed" in changed.text
            assert "Memory increase" in changed.text and "CPU increase" in changed.text
            assert "65000" not in changed.text.split("</pre>")[0] and proc.call_count == 2
            trend = await follow(client, before, "TREND")
            assert "SAMPLE 1 │" in trend.text and "SAMPLE 4 │" in trend.text and "SAMPLE 6 │" in trend.text
            assert "SAMPLE 3 │" not in trend.text and "ZincBurst" not in trend.text
            assert "mean 43.5%" in trend.text and "peak 45.0%" in trend.text
            assert "SAMPLE 6" in (await follow(client, trend, "LATEST OVERVIEW")).text
            assert "Compared with SAMPLE 1" in (await follow(client, trend, "COMPARE FIRST AND LAST")).text
            assert system.call_count == 4 and proc.call_count == 2
            replay = await follow(client, before, "TREND")
            assert "SAMPLE 4 │" in replay.text and system.call_count == 4
            later = await follow(client, trend, "SAMPLE AGAIN")
            assert "SAMPLE 9 │" in later.text and "SAMPLE 1 · expired" in later.text
            assert "peak 48.0%" in later.text and system.call_count == 7 and proc.call_count == 2
            renewed = await get(client, first)
            assert "SYSTEM SAMPLE 10" in renewed.text and "PROCESS SAMPLE 11" in renewed.text
            assert system.call_count == 8 and proc.call_count == 3

    asyncio.run(scenario())
