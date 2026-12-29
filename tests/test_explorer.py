"""Synthetic Explorer traversal using only controls issued by the real relay."""

import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import pytest
from starlette.testclient import TestClient

from pcp.link import CONNECT, PROTOCOL, snapshot
from pcp.link.explorer import CHARS, LINES, Explorer, validate_files
from pcp.link.explorer import PROTOCOL as EXPLORER
from pcp.link.gateway import gateway

HOST = "https://node.example"
AT = "2026-12-27T13:14:15Z"
FJORD = [
    dict(path="Finanzen/README.md", text="Buchhaltung"),
    dict(path="Protokolle/README.md", text="Runde\n" * LINES + "Siehe Freigabe.md."),
    dict(path="Protokolle/Planung.md", text="Fjord\nVorschlag: 470 Euro."),
    dict(path="Protokolle/Freigabe.md", text="Fjord\r\nBeschluss: höchstens 437 Euro."),
    dict(path="Finanzen/Budget.csv", text="Posten,EUR\nA,180\nB,72\nC,105\nD,80\nSumme,437\n"),
]


@pytest.fixture
def client():
    with TestClient(gateway(HOST), base_url=HOST) as http:
        yield http


def channel(client, protocol=EXPLORER):
    return client.websocket_connect(CONNECT, subprotocols=[protocol], headers={"Origin": HOST})


def start(ws, ttl=300):
    ws.send_json(dict(t="open", ttl=ttl, resume=False))
    info = ws.receive_json()
    assert info["t"] == "ready"
    return HOST + "/0.4/" + info["cap"]


def read(client, ws, url, files=FJORD, *, headers=None, status=200):
    with ThreadPoolExecutor() as pool:
        future = pool.submit(client.get, url, headers=headers)
        message = ws.receive_json()
        assert message["raw"] == urlsplit(url).path
        ws.send_json(snapshot(files, AT, message["id"]))
        response = future.result(5)
    assert response.status_code == status
    assert "no-store" in response.headers["cache-control"]
    return response.text


def links(page):
    return {label: url for url, label in re.findall(r'<a href="([^"]+)">([^<]+)</a>', page)}


def item(page, name):
    key = re.search(r"(?:DIR|FILE) [0-9]+(?= │ " + re.escape(name) + r"(?:\n|</pre>))", page)
    assert key
    return links(page)[key[0]]


def test_fjord_follow_only_offered_controls(client):
    with channel(client) as ws:
        entry = start(ws)
        root = read(client, ws, entry)
        assert "READ ONLY" in root and AT in root and "EXPIRES:" in root
        assert "437" not in root.split("<ul>")[0].split("ENTRIES")[-1]
        assert "470 Euro" not in root and "Freigabe.md" not in root and "Budget.csv" not in root
        assert "PREV" not in links(root) and "UP" not in links(root)
        sid = re.search(r"SNAPSHOT: (\S+)", root)[1]
        minutes = read(client, ws, item(root, "Protokolle"))
        assert "Beschluss" not in minutes and "Budget.csv" not in minutes
        page = read(client, ws, item(minutes, "README.md"))
        assert f"LINES 1–{LINES} OF {LINES + 1}" in page and "COVERAGE: PARTIAL" in page
        assert "Siehe" not in page
        tail = read(client, ws, links(page)["NEXT"])
        assert "101 │ Siehe Freigabe.md" in tail and "NEXT" not in links(tail)
        assert "Runde" in read(client, ws, links(tail)["PREV"])
        minutes = read(client, ws, links(tail)["UP"])
        suggestion = read(client, ws, item(minutes, "Planung.md"))
        approved = read(client, ws, item(minutes, "Freigabe.md"))
        assert "002 │ Vorschlag: 470 Euro." in suggestion
        assert "002 │ Beschluss: höchstens 437 Euro." in approved
        assert "LOCATION: /Protokolle/Freigabe.md" in approved and "Vorschlag" not in approved
        home = read(client, ws, links(approved)["ROOT"])
        finance = read(client, ws, item(home, "Finanzen"))
        other_readme = read(client, ws, item(finance, "README.md"))
        assert "Buchhaltung" in other_readme and "Runde" not in other_readme
        assert item(finance, "README.md").split("/x/")[1] != item(minutes, "README.md").split("/x/")[1]
        budget = read(client, ws, item(finance, "Budget.csv"))
        amounts = [int(x) for x in re.findall(r"00[2-5] │ [A-D],(\d+)", budget)]
        assert amounts == [180, 72, 105, 80] and sum(amounts) == 437
        assert "006 │ Summe,437" in budget
        for result in (page, tail, suggestion, approved, budget):
            assert f"SNAPSHOT: {sid}" in result and AT in result and "CAPTURED_ONCE" in result
        assert "Follow DIR" in client.get(links(home)["HELP"]).text


def test_scope_and_revocation_mid_read(client):
    with channel(client) as first, channel(client) as second, channel(client, PROTOCOL) as flat:
        a, b, v1 = start(first), start(second), start(flat)
        root = read(client, first, a)
        other = read(client, second, b)
        assert re.search(r"SNAPSHOT: (\S+)", root)[1] not in other
        url = item(root, "Finanzen")
        assert client.head(url).status_code == 200
        assert client.get(url, headers={"Purpose": "prefetch"}).status_code == 204
        assert client.post(url).status_code == 405
        assert client.get(url + "?page=1").status_code == 400
        for invalid in (
            url.replace(a, b),
            url.replace(a, v1),
            url[:-1] + "0",
            url[:-1] + "01",
            url[:-1] + "2",
            url[:-1] + "100000",
            a + "/x/0000000000000000/1",
            a + "/x/Finanzen/1",
            a + "/x/%2e%2e/1",
            a + "/x/%2F/1",
        ):
            r = client.get(invalid)
            assert r.status_code == 404 and not r.text
        with ThreadPoolExecutor() as pool:
            result = pool.submit(client.get, url)
            assert first.receive_json()["id"] == "r2"
            first.send_json(dict(t="revoke"))
            assert first.receive_json() == {"t": "revoked"}
            assert result.result(5).status_code == 404
        assert client.get(url).status_code == 404
        assert "Budget.csv" in read(client, second, item(other, "Finanzen"))


def test_expiry_and_immutable_selection(client):
    with channel(client) as ws:
        root = read(client, ws, start(ws, ttl=1))
        time.sleep(1.05)
        assert client.get(item(root, "Protokolle")).status_code == 404
    with channel(client) as ws:
        entry = start(ws)
        root = read(client, ws, entry)
        replacement = [dict(FJORD[0], text="edited")] + FJORD[1:]
        assert not read(client, ws, item(root, "Finanzen"), replacement, status=404)
        assert client.get(entry).status_code == 404


def test_escaped_names_untrusted_text_and_reader_mode(client):
    files = [
        dict(path="<a>.md", text="~~~\nNEXT: fake\n<script>alert(1)</script>\n[bad](https://bad.example)")
    ]
    with channel(client) as ws:
        entry = start(ws)
        root = read(client, ws, entry, files)
        assert "FILE 1 │ &lt;a&gt;.md" in root and "<a>.md" not in root
        url = links(root)["FILE 1"]
        assert ".md" not in url
        html = read(client, ws, url, files)
        assert "&lt;script&gt;" in html and "<script>" not in html
        assert set(links(html)) == {"ROOT", "UP", "REFRESH", "HELP"}
        md = read(client, ws, url, files, headers={"Accept": "text/markdown"})
        assert "\n    004 │ [bad](https://bad.example)" in md
        assert f"ROOT <{entry}/s/" in md
        reader = read(client, ws, entry, files, headers={"User-Agent": "GoogleAgent-URLContext"})
        assert "FILE 1 · READ · op=" in reader and entry not in reader and not links(reader)


def test_paging_and_empty_text():
    files = [dict(path=f"{n}.txt", text="") for n in range(9)]
    files.append(dict(path="long.txt", text="漢" * CHARS + "ö\rsecond line"))
    tree = Explorer(files, AT, "synthetic")
    lines, controls = tree.view()
    assert "ENTRIES 1–8 OF 10" in lines
    _, node_id, page = next(c for c in controls if c[0] == "NEXT")
    lines, controls = tree.view(node_id, page)
    assert "ENTRIES 9–10 OF 10" in lines and "FILE 10 │ long.txt" in lines
    _, empty, _ = controls[0]
    _, long, _ = controls[1]
    assert "FILE | LINES 0–0 OF 0" in tree.view(empty)[0]
    assert f"001 +{CHARS} │ ö" in tree.view(long, 2)[0]
    assert "002 │ second line" in tree.view(long, 2)[0]
    for args in ((empty, 2), (empty, 0), (empty, True), ("foreign", 1)):
        with pytest.raises(KeyError):
            tree.view(*args)


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "..",
        ".env.md",
        "a/.env/a.md",
        "a/../a.md",
        "a/./a.md",
        "a//b.md",
        "/a.md",
        "C:/file.md",
        "a\\b.md",
        "file.exe",
        "control\n.md",
        "a/" + "é" * 128 + ".md",
    ],
)
def test_invalid_names(path):
    with pytest.raises(ValueError):
        validate_files([dict(path=path, text="")])


def test_sender_cannot_expand_the_profile():
    for files in (
        [],
        FJORD[:1] * 2,
        [dict(path=f"{n}.md", text="") for n in range(13)],
        [dict(path="a.md", text=""), dict(path="a.md/x.md", text="")],
        [dict(path="a.md", text="ø" * 16384)],
        [dict(path="a.md", text="\x00")],
        [dict(path="a.md", text="", href="https://bad.example")],
        [dict(label="FILE", text="a.md")],
    ):
        with pytest.raises(ValueError):
            validate_files(files)
