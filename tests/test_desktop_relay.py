"""Loopback-only ASGI tests with a synthetic Desktop peer. All links are disposable."""

import base64
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pcp import desktop_relay as relay

ORIGIN = "https://relay.example"


@pytest.fixture
def client():
    with TestClient(relay.desktop_relay(ORIGIN), base_url=ORIGIN) as c:
        yield c


@contextmanager
def desktop(client, ttl=3600):
    with client.websocket_connect(relay.CONNECT, subprotocols=[relay.PROTOCOL]) as ws:
        ws.send_json({"t": "open", "ttl": ttl})
        hello = ws.receive_json()
        assert re.fullmatch(r"[a-zA-Z0-9_-]{22}", hello["cap"])
        assert hello == {"t": "ready", "ttl": ttl, "cap": hello["cap"]}
        yield ws, ORIGIN + relay.PREFIX + "/" + hello["cap"]


def fetch(client, ws, url, reply, *, node="root", headers=None):
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(client.get, url, headers=headers)
        msg = ws.receive_json()
        assert msg == {"t": "read", "id": msg["id"], "node": node}
        assert re.fullmatch(r"[a-zA-Z0-9_-]{16}", msg["id"])
        ws.send_json({"id": msg["id"], **reply})
        return future.result(timeout=3)


def links(html):
    return {caption: url for url, caption in re.findall(r'<a href="([^"]+)">([^<]+)</a>', html)}


def test_only_server_issued_handles_and_live_reads(client, caplog):
    with desktop(client) as (ws, url), desktop(client) as (_, other):
        assert client.head(url).status_code == 204
        for hint in [{"Purpose": "preview"}, {"Sec-Purpose": "prefetch"}, {"User-Agent": "Slackbot"}]:
            assert client.get(url, headers=hint).status_code == 204
        assert client.post(url).status_code == 405
        assert client.request("GET", url, content=b"body").status_code == 400
        for suffix in ["/", "/not_a_path", "/s/short", "/a%2Fb", "/" + ("0" * 16)]:
            assert client.get(url + suffix).status_code == 404
        frame = {
            "lines": ["<script>fake()</script>\n[bad](https://not-a-control.example)"],
            "links": [{"node": "LOCAL_ONLY_ID", "label": "<a href='test'>Do not follow</a>"}],
        }
        response = fetch(
            client,
            ws,
            url + "?utm_source=chatgpt.com&node=untrusted",
            frame,
            headers={"Authorization": "Bearer not-for-the-desktop"},
        )
        assert response.status_code == 200
        assert "utm_source" not in response.text and "untrusted" not in response.text
        assert "RENDERED_AT" in response.text and "EXPIRES" in response.text
        assert response.headers["content-type"] == "text/html; charset=utf-8"
        assert "no-store" in response.headers["cache-control"]
        assert response.headers["referrer-policy"] == "no-referrer"
        assert "sandbox" in response.headers["content-security-policy"]
        assert "LOCAL_ONLY_ID" not in response.text and "&lt;script&gt;" in response.text
        choices = links(response.text)
        assert set(choices) == {"OPEN 1", "REFRESH"}
        child = choices["OPEN 1"]
        assert child.startswith(url + "/") and len(child) == len(url) + 17
        assert client.get(other + child[len(url) :]).status_code == 404
        markdown = fetch(client, ws, choices["REFRESH"], frame, headers={"Accept": "text/markdown"})
        assert markdown.headers["content-type"] == "text/markdown; charset=utf-8"
        assert "RENDERED_AT" in markdown.text and "EXPIRES" in markdown.text
        assert "\n    [bad](" in markdown.text and f"- OPEN 1 <{child}>" in markdown.text
        detail = fetch(client, ws, child, {"lines": ["Fjord 437"], "links": []}, node="LOCAL_ONLY_ID")
        assert "437" in detail.text and links(detail.text)["ROOT"] == url
        fresh = links(detail.text)["REFRESH"]
        assert fresh.startswith(child + "/s/")
        changed = fetch(client, ws, fresh, {"error": "unavailable"}, node="LOCAL_ONLY_ID")
        assert changed.status_code == 404 and "437" not in changed.text
        ws.send_json({"t": "stop"})
        with pytest.raises(WebSocketDisconnect) as stopped:
            ws.receive_json()
        assert stopped.value.code == 1000
        assert client.get(url).status_code == client.get(child).status_code == 404
    assert not any(url in r.getMessage() for r in caplog.records if r.name.startswith("pcp"))


def test_full_page_size_excludes_relay_metadata(client):
    with desktop(client) as (ws, url):
        response = fetch(client, ws, url, {"lines": [""] * 1999 + ["x" * (512 * 1024)], "links": []})
        assert response.status_code == 200 and "EXPIRES" in response.text


@pytest.mark.parametrize(
    "mime,raw,name",
    [
        ("image/jpeg", b"\xff\xd8\xff\xdbsynthetic", "file.jpg"),
        ("image/png", b"\x89PNG\r\n\x1a\n", "file.png"),
        ("image/webp", b"RIFF\x04\x00\x00\x00WEBP", "file.webp"),
        ("application/pdf", b"%PDF-1.6\n%%EOF", "Fjord ä.pdf"),
        ("application/octet-stream", b"synthetic", "example.html"),
    ],
)
def test_images_and_attachments(client, mime, raw, name):
    with desktop(client) as (ws, url):
        frame = {"mime": mime, "data": base64.b64encode(raw).decode(), "name": name}
        result = fetch(client, ws, url, frame, headers={"Accept": mime})
        assert result.status_code == 200 and result.content == raw
        assert result.headers["content-type"] == mime
        assert result.headers["x-content-type-options"] == "nosniff"
        assert "no-store" in result.headers["cache-control"]
        disposition = result.headers["content-disposition"]
        if mime.startswith("image/"):
            assert disposition == "inline"
        else:
            assert disposition.startswith("attachment; filename*=UTF-8''")
            assert disposition.endswith(".bin" if mime.endswith("stream") else "%C3%A4.pdf")


@pytest.mark.parametrize(
    "bad",
    [
        {"lines": ["bad"], "links": [{"label": "open", "node": "https://external.example"}]},
        {"lines": ["x"] * 2001, "links": []},
        {"lines": ["x"], "links": [], "path": "other"},
        {"id": "unknown", "lines": [], "links": []},
        {"error": "not-allowed"},
        {"mime": "text/html", "data": "eA=="},
        {"mime": "image/png", "data": "eA=="},
        {"mime": "application/octet-stream", "name": "Folder/readme.md", "data": "eA=="},
        {"mime": "application/octet-stream", "data": "invalid"},
    ],
)
def test_invalid_frame_revokes_and_drops_pending_read(client, bad):
    with desktop(client) as (ws, url):
        assert fetch(client, ws, url, bad).status_code == 404
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1008
        assert client.head(url).status_code == 404


def test_native_handshake_and_bounded_session_count(client):
    for kwargs in [
        {"subprotocols": ["unknown"]},
        {"subprotocols": [relay.PROTOCOL], "headers": {"Origin": ORIGIN}},
    ]:
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(relay.CONNECT, **kwargs):
            pytest.fail("Invalid handshake admitted")
    for ttl in [0, -1, True, 3601]:
        with pytest.raises(WebSocketDisconnect), desktop(client, ttl):
            pytest.fail("Unexpected TTL")
    with client.websocket_connect(relay.CONNECT, subprotocols=[relay.PROTOCOL]) as ws:
        ws.send_text('{"t":"open","ttl":10,"ttl":300}')
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    with ExitStack() as stack:
        for _ in range(4):
            stack.enter_context(desktop(client))
        with pytest.raises(WebSocketDisconnect), desktop(client):
            pytest.fail("Per-client limit not applied")


def test_reverse_order_and_inflight_limit(client):
    with desktop(client) as (ws, url), ThreadPoolExecutor(4) as pool:
        waiting = []
        for i in range(4):
            future = pool.submit(client.get, url)
            waiting.append((i, future, ws.receive_json()["id"]))
        assert client.get(url).status_code == 429
        for i, future, key in reversed(waiting):
            ws.send_json({"id": key, "lines": [f"Answer {i}"], "links": []})
            assert f"Answer {i}" in future.result(timeout=2).text


def test_stop_disconnect_expiry_and_timeout(client, monkeypatch):
    with desktop(client) as (ws, url), ThreadPoolExecutor(1) as pool:
        read = pool.submit(client.get, url)
        ws.receive_json()
        ws.send_json({"t": "stop"})
        assert read.result(timeout=2).status_code == 404
    with desktop(client) as (_, url):
        assert client.head(url).status_code == 204
    assert client.head(url).status_code == 404
    with desktop(client, ttl=1) as (ws, url):
        with pytest.raises(WebSocketDisconnect) as ended:
            ws.receive_json()
        assert ended.value.code == 1000 and client.get(url).status_code == 404
    monkeypatch.setattr(relay, "WAIT", 0.15)
    with desktop(client) as (ws, url):
        assert client.get(url).status_code == 504
        assert client.head(url).status_code == 404


def test_binary_and_wire_size_limits(client, monkeypatch):
    monkeypatch.setattr(relay, "MAX_BINARY", 4)
    with desktop(client) as (ws, url):
        frame = {"mime": "application/octet-stream", "data": base64.b64encode(b"12345").decode()}
        assert fetch(client, ws, url, frame).status_code == 404
    monkeypatch.setattr(relay, "MAX_FRAME", 90)
    with desktop(client) as (ws, url):
        assert fetch(client, ws, url, {"lines": ["A" * 90], "links": []}).status_code == 404
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1009


def test_dedicated_reader_keeps_every_non_reader_protocol_closed():
    with TestClient(relay.desktop_reader(ORIGIN), base_url=ORIGIN) as reader:
        for route in (relay.NOTE_CONNECT, relay.SESSION_CONNECT):
            with (
                pytest.raises(WebSocketDisconnect),
                reader.websocket_connect(route, subprotocols=[relay.PROTOCOL]),
            ):
                pytest.fail("A non-reader socket was accepted")
        with reader.websocket_connect(
            relay.CONNECT, subprotocols=[relay.SEARCH_PROTOCOL, relay.PROTOCOL]
        ) as peer:
            assert peer.accepted_subprotocol == relay.PROTOCOL
            peer.send_json({"t": "open", "ttl": 300, "verifier": "0" * 64})
            with pytest.raises(WebSocketDisconnect):
                peer.receive_json()
        with desktop(reader) as (ws, url):
            assert fetch(reader, ws, url, {"lines": ["read only"], "links": []}).status_code == 200
            for suffix in ("/write", "/receipt/" + "a" * 16, "/n/" + "b" * 16 + "/b/note/add/wrong"):
                assert reader.get(url + suffix).status_code == 404
            assert reader.get(url.replace("/v1/", "/v2/")).status_code == 404


def test_read_only_file_share_allows_bursts_on_child_links():
    with TestClient(relay.desktop_reader(ORIGIN), base_url=ORIGIN) as client, desktop(client) as (ws, url):
        root = fetch(
            client,
            ws,
            url,
            {
                "lines": ["Files · selected entries"],
                "links": [{"label": f"FILE sample{i}.md", "node": f"sample_{i}"} for i in range(9)],
            },
        )
        hrefs = links(root.text)
        with ThreadPoolExecutor(9) as pool:
            jobs = [pool.submit(client.get, hrefs[f"OPEN {i + 1}"]) for i in range(9)]
            # Hold four, then release the requests in waves.
            for n in (4, 4, 1):
                group = [ws.receive_json() for _ in range(n)]
                for item in group:
                    ws.send_json({"id": item["id"], "lines": [item["node"]], "links": []})
            assert all(f"sample_{i}" in task.result(timeout=3).text for i, task in enumerate(jobs))
