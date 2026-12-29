"""Follow the combined start link using two synthetic, independently revocable sources."""

import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from html import unescape
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pcp.app import create_app
from pcp.applications.snapshot import Snapshot
from pcp.chat_profile import PREFIX
from pcp.cockpit import make_cockpit
from pcp.config import Settings
from pcp.storage import Storage

ORIGIN = "https://node.example"
STAMP = "2026-12-28T00:00:00Z"


@pytest.fixture
def node(tmp_path, clock):
    cfg = Settings(db_path=tmp_path / "node.db", public_base_origin=ORIGIN, mount_prefix="/pcp/0.4")
    db = Storage(cfg.db_path, clock=clock)
    ws = db.seed_nordlicht_v05_workspace()
    with (
        TestClient(make_cockpit(cfg, db), base_url=ORIGIN) as owner,
        TestClient(create_app(cfg, storage=db), base_url=ORIGIN) as public,
    ):
        yield owner, public, db, ws.id


def start(node, features, **params):
    owner, _, _, wid = node
    draft = {
        "access": "selected",
        "ttl": 3600,
        "label": "Chat",
        "layout": {"sections": [{"name": "notes", "mode": "pick", "ids": ["1"]}]},
    }
    res = owner.post(
        "/_cockpit/chat/start",
        data={"wid": wid, "draft": json.dumps(draft), "mode": "url", "features": features, **params},
        headers={"X-PCP-Cockpit": "1"},
    )
    assert res.status_code == 200, res.text
    return res.json()


def link(r, label):
    assert r.status_code == 200, r.text
    return next(
        unescape(url)
        for url, caption in re.findall(r'<a href="([^"]+)">([^<]+)</a>', r.text)
        if unescape(caption).split(" · ")[0] == label
    )


@contextmanager
def open_peer(c):
    with (
        ThreadPoolExecutor(1) as pool,
        c.websocket_connect(PREFIX + "/connect", subprotocols=["pcp-chat.v1"]) as ws,
    ):
        ws.replies = pool
        yield ws


def pair(ws, s, kind):
    ws.send_json(dict(source=kind, key=s["pairing"][kind], request_id=s["request_id"]))
    return ws.receive_json()


def fetch(ws, c, url, frame):
    def reply():
        msg = ws.receive_json()
        ws.send_json(dict(id=msg["id"], **frame))
        return msg

    # A rejected URL must fail the test instead of waiting indefinitely for a missing frame.
    future = ws.replies.submit(reply)
    response = c.get(url)
    try:
        return response, future.result(timeout=2)
    except TimeoutError:
        pytest.fail(f"HTTP {response.status_code} without a device request")


def test_combined_read_only_composer(node, caplog):
    owner, c, db, wid = node
    s = start(node, "writing")
    assert s["message"].count("https://") == 1
    url = s["url"]
    root = c.get(url)
    assert "note.1" in root.text and "note.2" not in root.text
    assert "note.2" not in c.get(link(root, "NOTES")).text
    assert "href" not in c.get(url, headers={"User-Agent": "Google"}).text
    assert "no-store" in root.headers["cache-control"]
    assert c.head(url).status_code == 204
    assert c.post(url).status_code == 405
    assert c.get(url, headers={"Purpose": "prefetch"}).status_code == 204
    assert c.get(url + "?path=x").status_code == 400
    assert c.get(link(root, "WRITE"), headers={"User-Agent": "Google"}).status_code == 404
    page = root
    for label in ["WRITE", "NUMBERS", "DIGIT 4", "DIGIT 3"]:
        page = c.get(link(page, label))
    resume = link(page, "RESUME")
    wrong = link(page, "DIGIT 0")
    assert c.get(resume + "x").status_code == 404
    with TestClient(
        create_app(
            Settings(db_path=db.db_path, public_base_origin=ORIGIN, mount_prefix="/pcp/0.4"), storage=db
        ),
        base_url=ORIGIN,
    ) as other:
        page = other.get(resume)
        assert "TEXT 43" in page.text
        for label in ["DIGIT 7", "FOLLOW euros.", "PREVIEW"]:
            page = other.get(link(page, label))
        assert "430" in other.get(wrong).text
    draft = unescape(re.search(r'<pre id="draft">(.+?)</pre>', page.text)[1])
    assert json.loads(draft) == {
        "v": 1,
        "request_id": s["request_id"],
        "base_state": "v5",
        "note": "437 euros.",
    }
    assert db.get_workspace_version(wid) == 5

    def send(action, **values):
        return owner.post(
            "/_cockpit/chat/" + action,
            data={"request_id": s["request_id"], "wid": wid, **values},
            headers={"X-PCP-Cockpit": "1"},
        ).json()

    review = send("preview", draft=draft)
    verified = send("confirm", review_id=review["review_id"])
    assert verified["status"] == "verified" and verified["note"] == "437 euros."
    assert c.get(resume).status_code == 409
    assert "437 euros." not in c.get(url).text
    db.revoke_grant(str(s["grant_id"]))
    assert c.get(url).status_code == 404
    assert not any(s["cap"] in r.getMessage() for r in caplog.records if r.name.startswith("pcp"))


def test_browser_snapshot_disappears_independently(node, clock):
    _, c, db, wid = node
    s = start(node, "files")
    with open_peer(c) as ws:
        assert pair(ws, s, "files")["ttl"] == 300
        with open_peer(c) as ws2, pytest.raises(WebSocketDisconnect):
            pair(ws2, s, "files")
        r = c.get(s["url"])
        url = link(r, "FILES")
        assert s["pairing"]["files"] not in r.text
        frame = dict(files=[{"path": "Finance/memo.md", "text": "<script>fake</script>"}], observed=STAMP)
        for label in ["DIR 1", "FILE 1", None]:
            res, msg = fetch(ws, c, url, frame)
            assert msg["t"] == "read" and "path" not in msg and "cap" not in msg
            if label:
                assert "fake" not in res.text
                url = link(res, label)
        assert "&lt;script&gt;" in res.text
        clock.advance(301)
        assert c.get(url).status_code == 404
        assert "snapshot unavailable" in c.get(s["url"]).text
    assert db.get_workspace_version(wid) == 5


def test_snapshot_cannot_change_mid_read(node):
    _, c, _, _ = node
    s = start(node, "files")
    with open_peer(c) as ws:
        pair(ws, s, "files")
        url = link(c.get(s["url"]), "FILES")
        frame = dict(files=[{"path": "memo.md", "text": "v1"}], observed=STAMP)
        first, _ = fetch(ws, c, url, frame)
        frame["files"][0]["text"] = "private"
        second, _ = fetch(ws, c, link(first, "FILE 1"), frame)
        assert second.status_code == 404 and "private" not in second.text


def executor(session):
    return f"{ORIGIN}{PREFIX}/act/{session['request_id']}/{session['pairing']['executor']}"


def guidance(c, base, state, *, media="text/html"):
    page = c.get(base, headers={"Accept": media})
    assert page.status_code == 200 and page.headers["content-type"].startswith(media)
    assert "no-store" in page.headers["cache-control"]
    assert f"STATE {state}" in page.text
    nonce = re.search(r"\bNONCE: ([a-zA-Z0-9_-]{16})(?![a-zA-Z0-9_-])", page.text)[1]
    assert "/n/{nonce}/b/playground/" in page.text and f"/n/{nonce}/" not in page.text
    assert "href=" not in page.text
    return nonce, page.text


@pytest.mark.parametrize("listener", ["public", "local"])
def test_live_mac_read_and_one_shot_actions(node, caplog, listener):
    caplog.set_level("INFO", logger="pcp")
    owner, public, db, _ = node
    c = owner if listener == "local" else public
    s = start(node, "mac,screen,actions")
    with open_peer(c) as ws:
        hello = pair(ws, s, "mac")
        assert hello["screen"] and hello["actions"]
        root = c.get(s["url"])
        url = link(root, "MAC")
        base = executor(s)
        assert c.head(url).status_code == 204
        assert c.get(url + "/forged").status_code == 404
        before = c.get(base)
        assert before.status_code == 200 and "/playground/" not in before.text
        assert (
            c.get(base + "/n/A123456789012345/b/playground/text/v17/sample_message/Test").status_code == 404
        )
        frame = dict(
            lines=["Field name"],
            links=[{"label": "<login>", "node": "info"}],
            state="v17",
            actions=[dict(op="text", target="sample_message")],
        )
        r, msg = fetch(ws, c, url, frame)
        assert msg["t"] == "read" and msg["node"] == "root" and "&lt;login&gt;" in r.text
        nonce, guide = guidance(c, base, "v17")
        assert "sample_message" in guide and "sample_title" not in guide and "sample_preview" not in guide
        reader = root.text + r.text + s["message"]
        assert all(secret not in reader for secret in (*s["pairing"].values(), nonce, PREFIX + "/act/"))

        value = "Fjord · 437 € /--/ literal %2F\n第二行"
        path = f"{base}/n/{nonce}/b/playground/text/v17/sample_message/" + quote(value, safe="")
        receipt = f"{base}/receipt/{nonce}"
        assert c.get(receipt).status_code == 404
        expected = dict(status="verified", state="v18")
        first, msg = fetch(ws, c, path, expected)
        assert msg["t"] == "act" and msg["action_id"] == nonce
        assert (msg["state"], msg["op"], msg["target"], msg["text"]) == (
            "v17",
            "text",
            "sample_message",
            value,
        )
        assert s["pairing"]["executor"] not in json.dumps(msg)
        assert first.status_code == 200 and first.json() == expected
        assert c.get(path).json() == c.get(receipt).json() == expected
        assert c.get(path.replace("/b/", "/batch/")).json() == expected
        assert c.get(path + "changed").status_code == 409
        assert c.get(path.replace("%2F", "%2f", 1)).status_code == 409
        assert 400 <= c.get(path.replace(nonce, "B123456789012345")).status_code < 500

        other, msg = fetch(
            ws,
            c,
            link(r, "OPEN 1"),
            dict(state="v18", lines=["Fjord"], actions=[{"op": "preview", "target": "sample_preview"}]),
        )
        assert msg["t"] == "read" and msg["node"] == "info" and "Fjord" in other.text
        second, guide = guidance(c, base, "v18", media="text/markdown")
        assert second != nonce and "sample_preview" in guide and "sample_message" not in guide
        click = f"{base}/n/{second}/b/playground/preview/v18/sample_preview"
        res, msg = fetch(ws, c, click, {"error": "unavailable"})
        assert (msg["t"], msg["op"], msg["target"], msg["text"]) == ("act", "preview", "sample_preview", "")
        assert res.json()["status"] == "unknown"
        assert c.get(click).json() == c.get(f"{base}/receipt/{second}").json() == res.json()
        fixture = b"\x89PNG\r\n\x1a\n"
        image, msg = fetch(ws, c, link(r, "WINDOW IMAGE"), {"image": base64.b64encode(fixture).decode()})
        assert msg["t"] == "image" and image.content == fixture
        db.revoke_grant(str(s["grant_id"]))
        for address in (url, base, path, receipt, click):
            assert c.get(address).status_code == 404
        for record in caplog.records:
            if record.name.startswith("pcp"):
                private = (s["pairing"]["executor"], nonce, value, quote(value, safe=""))
                assert all(secret not in record.getMessage() for secret in private)


def test_executor_rejects_legacy_post_and_unsafe_or_unobserved_gets(node):
    _, c, _, _ = node
    s = start(node, "mac,actions")
    base = executor(s)
    with open_peer(c) as ws:
        pair(ws, s, "mac")
        url = link(c.get(s["url"]), "MAC")
        frame = dict(state="rev1", actions=[dict(op="text", target="sample_title")])
        fetch(ws, c, url, frame)
        nonce, _ = guidance(c, base, "rev1")
        prefix = f"{base}/n/{nonce}/b/playground"
        action = prefix + "/text/rev1/sample_title/Fjord"
        receipt = f"{base}/receipt/{nonce}"
        old = dict(
            request_id=s["request_id"],
            action_id=nonce,
            state="rev1",
            op="text",
            target="sample_title",
            text="Fjord",
        )
        assert c.get(PREFIX + "/act").status_code == 404
        for path in (PREFIX + "/act", base, action, receipt):
            res = c.post(path, headers={"Authorization": "Bearer " + s["pairing"]["executor"]}, json=old)
            assert res.status_code == 405 and res.headers["allow"] == "GET, HEAD"
        for path in (base, action, receipt):
            assert c.head(path).status_code == 204
            for hint in (
                {"Purpose": "preview"},
                {"Sec-Purpose": "prefetch;prerender"},
                {"User-Agent": "Slackbot"},
                [("User-Agent", "Reader"), ("User-Agent", "Slackbot")],
            ):
                result = c.get(path, headers=hint)
                assert result.status_code == 204 and not result.content
        for headers in (
            {"Cookie": "example=true"},
            {"Authorization": "Bearer " + s["pairing"]["executor"]},
            {"Origin": "https://elsewhere.example"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Host": "other.example"},
        ):
            assert c.get(action, headers=headers).status_code == 403
        assert c.request("GET", action, content=b"body").status_code == 400
        assert c.get(action.replace("Fjord", "%41" * 800)).status_code == 414
        for path in (base, action, receipt):
            assert c.get(path + "?preview=1").status_code == 400
        for path in (
            action.replace(nonce, "short"),
            action.replace(nonce, "A" * 17),
            action.replace(nonce, "@" * 16),
            action.replace("/rev1/", "/stale/"),
            action.replace("/sample_title/", "/sample_message/"),
            action.replace("/sample_title/", "/submit/"),
            action.replace("Fjord", ""),
            action.replace("Fjord", "%FF"),
            action.replace("Fjord", "%00"),
            action.replace("Fjord", "%ZZ"),
            action.replace("Fjord", "%2E"),
            action.replace("Fjord", "%2E%2E"),
            action.replace("Fjord", "%2D%2D"),
            action.replace("Fjord", "--"),
            action.replace("Fjord", "a/b"),
            action.replace("Fjord", "a" * 1025),
            action + "/--/playground/clear/rev1/sample_title",
            action.replace("/b/", "/b/opt/dry_run/--/"),
            prefix + "/preview/rev1/sample_preview",
            prefix + "/clear/rev1/sample_title/unexpected",
            prefix + "/clear/rev1/sample_preview",
            prefix + "/send/rev1/sample_title",
        ):
            assert c.get(path).status_code == 404
        assert c.get(receipt).status_code == 404
        # The first device frame after all probes must be this explicit, still-authorized request.
        res, msg = fetch(ws, c, action, dict(status="verified", state="rev2"))
        assert msg["action_id"] == nonce and msg["op"] == "text" and msg["text"] == "Fjord"
        assert res.json() == c.get(receipt).json() == {"status": "verified", "state": "rev2"}


def test_executor_rechecks_observations_and_reserves_nonce_before_dispatch(node):
    _, c, _, _ = node
    s = start(node, "mac,actions")
    base = executor(s)
    with open_peer(c) as ws:
        pair(ws, s, "mac")
        mac = link(c.get(s["url"]), "MAC")
        controls = [dict(op="text", target="sample_title")]
        fetch(ws, c, mac, dict(state="old", actions=controls))
        nonce, _ = guidance(c, base, "old")
        stale = f"{base}/n/{nonce}/b/playground/text/old/sample_title/A"
        fetch(ws, c, mac, dict(state="new", actions=[]))
        assert "sample_title" not in c.get(base).text
        assert c.get(stale).status_code == 404
        fetch(ws, c, mac, dict(state="new", actions=controls))
        assert c.get(stale).status_code == 404
        nonce, _ = guidance(c, base, "new")
        action = f"{base}/n/{nonce}/b/playground/text/new/sample_title/B"
        receipt = f"{base}/receipt/{nonce}"
        with ThreadPoolExecutor(1) as pool:
            frame = ws.replies.submit(ws.receive_json)
            first = pool.submit(c.get, action)
            msg = frame.result(timeout=3)
            assert msg["t"] == "act" and msg["action_id"] == nonce
            assert c.get(receipt).json() == c.get(action).json() == {"status": "unknown", "state": None}
            assert c.get(action + "changed").status_code == 409
            ws.send_json(dict(id=msg["id"], status="verified", state="done"))
            assert first.result(timeout=6).json() == {"status": "verified", "state": "done"}
        assert c.get(receipt).json() == c.get(action).json() == {"status": "verified", "state": "done"}
        _, msg = fetch(ws, c, mac, dict(state="done", actions=[]))
        assert msg["t"] == "read"


@pytest.mark.parametrize("target", ["sample_title", "sample_message"])
def test_clear_is_scoped_to_the_observed_text_field(node, target):
    _, c, _, _ = node
    s = start(node, "mac,actions")
    with open_peer(c) as ws:
        pair(ws, s, "mac")
        url = link(c.get(s["url"]), "MAC")
        fetch(ws, c, url, dict(state="observed", actions=[dict(op="text", target=target)]))
        base = executor(s)
        nonce, guide = guidance(c, base, "observed")
        assert "clear" in guide.lower()
        path = f"{base}/n/{nonce}/b/playground/clear/observed/{target}"
        result, msg = fetch(ws, c, path, dict(status="verified", state="cleared"))
        assert (msg["state"], msg["op"], msg["target"], msg["text"]) == ("observed", "text", target, "")
        assert result.json() == {"status": "verified", "state": "cleared"}
        assert c.get(path).json() == c.get(f"{base}/receipt/{nonce}").json() == result.json()
        assert c.get(path.replace("/clear/", "/text/") + "/other").status_code == 409


def test_executor_expires_with_device_even_when_workspace_is_still_readable(node, clock):
    _, c, _, _ = node
    s = start(node, "mac,actions")
    with open_peer(c) as ws:
        pair(ws, s, "mac")
        root = link(c.get(s["url"]), "MAC")
        fetch(ws, c, root, dict(state="rev1", actions=[dict(op="preview", target="sample_preview")]))
        base = executor(s)
        nonce, _ = guidance(c, base, "rev1")
        action = f"{base}/n/{nonce}/b/playground/preview/rev1/sample_preview"
        receipt = f"{base}/receipt/{nonce}"
        result, _ = fetch(ws, c, action, dict(status="denied", state="rev1"))
        assert result.json() == c.get(receipt).json() == {"status": "denied", "state": "rev1"}
        clock.advance(301)
        assert c.get(s["url"]).status_code == 200
        for path in (base, action, receipt):
            assert c.get(path).status_code == 404


def test_mac_read_only_cannot_advertise_actions(node):
    _, c, _, _ = node
    s = start(node, "mac")
    with open_peer(c) as ws:
        assert not pair(ws, s, "mac")["actions"]
        url = link(c.get(s["url"]), "MAC")
        r, _ = fetch(ws, c, url, dict(state="rev1", actions=[dict(op="text", target="hidden")]))
        assert "hidden" not in r.text and "IMAGE" not in r.text
        assert c.get(url[:-3] + "image").status_code == 404


def test_application_selection_is_landing_only(node):
    _, c, db, wid = node
    db.applications.install_snapshot(
        Snapshot(id="fjord", name="Fjord", observed=STAMP, fields={"budget": "437", "extra": "SECRET"})
    )
    modules, scope = db.app_access("fjord", fields=["budget"])
    cap, grant = db.create_grant(wid, modules=modules, scope=scope, protocol_version="0.5")
    s = start(node, "", apps=str(grant.id))
    root = c.get(s["url"])
    url = link(root, f"APP {grant.id}")
    res = c.get(url, headers={"Accept": "text/markdown"})
    assert "437" in res.text and "SNAPSHOT" in res.text and "SECRET" not in res.text
    assert cap not in root.text + res.text
    assert c.get(url + "0").status_code == 404
    db.revoke_grant(str(grant.id))
    assert c.get(url).status_code == 404
    assert "unavailable" in c.get(s["url"]).text


def test_live_application_changes_and_does_not_extend_its_grant(node, clock, monkeypatch):
    from pcp.applications.anything import Endpoint

    _, c, db, wid = node
    upstream = []

    def get(url):
        upstream.append(url)
        return {"counter": len(upstream), "private": "never publish"}

    monkeypatch.setattr("pcp.applications.anything._get", get)
    db.applications.install_endpoint(
        Endpoint(
            id="status",
            name="Live status",
            url="https://synthetic.example/check/{project}",
            summary="Read a project",
            inputs={"project": "fjord"},
            fields={"counter": ["counter"], "extra": ["private"]},
        )
    )
    modules, scope = db.app_access("status", fields=["counter"])
    _, grant = db.create_grant(wid, modules=modules, scope=scope, protocol_version="0.5", ttl_seconds=60)
    s = start(node, "", apps=str(grant.id))
    url = link(c.get(s["url"]), f"APP {grant.id}")
    assert c.head(url).status_code == 204
    assert c.get(url, headers={"Purpose": "prefetch"}).status_code == 204
    assert not upstream
    for sequence in (1, 2):
        response = c.get(url)
        assert "LIVE JSON" in response.text and f"counter | {sequence}" in response.text
        assert "never publish" not in response.text and "synthetic.example" not in response.text
    clock.advance(61)
    assert c.get(url).status_code == 404
    assert upstream == ["https://synthetic.example/check/fjord"] * 2
    assert c.get(s["url"]).status_code == 200


def test_revoke_during_read_prevents_in_flight_disclosure(node):
    _, c, db, _ = node
    s = start(node, "files")
    with open_peer(c) as ws, ThreadPoolExecutor(1) as pool:
        pair(ws, s, "files")
        url = link(c.get(s["url"]), "FILES")
        response = pool.submit(c.get, url)
        msg = ws.receive_json()
        db.revoke_grant(str(s["grant_id"]))
        ws.send_json(dict(id=msg["id"], observed=STAMP, files=[dict(path="never-show.md", text="private")]))
        result = response.result(timeout=6)
        assert result.status_code == 404 and "never-show" not in result.text


def test_authorization_and_replay_stay_within_paired_session(node):
    _, c, db, _ = node
    first = start(node, "mac,actions,writing")
    other = start(node, "mac,actions,writing")
    assert c.get(other["url"].replace(other["cap"], first["cap"])).status_code == 404
    page = c.get(link(c.get(first["url"]), "WRITE"))
    alternate = (
        link(page, "NUMBERS")
        .replace(first["cap"], other["cap"])
        .replace(first["request_id"], other["request_id"])
    )
    assert c.get(alternate).status_code == 404
    with open_peer(c) as ws:
        pair(ws, first, "mac")
        path = link(c.get(first["url"]), "MAC")
        frame = dict(state="v1", actions=[dict(op="text", target="sample_title")])
        r, _ = fetch(ws, c, path, frame)
        assert r.status_code == 200
        base = executor(first)
        nonce, _ = guidance(c, base, "v1")
        action = f"{base}/n/{nonce}/b/playground/text/v1/sample_title/Test"
        receipt = f"{base}/receipt/{nonce}"
        for wrong in (
            base.replace(first["request_id"], other["request_id"]),
            base.replace(first["request_id"], "!"),
            base.replace(first["request_id"], "unknown"),
            base.replace(first["pairing"]["executor"], other["pairing"]["executor"]),
            base.replace(first["pairing"]["executor"], first["cap"]),
            base.replace(first["pairing"]["executor"], first["pairing"]["mac"]),
            base.replace(first["pairing"]["executor"], "short"),
        ):
            assert 400 <= c.get(wrong).status_code < 500
            assert 400 <= c.get(action.replace(base, wrong)).status_code < 500
        result, _ = fetch(ws, c, action, dict(status="verified", state="v1"))
        assert result.json()["status"] == "unknown"
        assert c.get(action).json() == c.get(receipt).json() == result.json()
        assert c.get(receipt.replace(base, executor(other))).status_code == 404
    assert c.get(path).status_code == 404
    for target in (base, action, receipt):
        assert c.get(target).status_code == 404
    assert db.get_workspace_version(1) == 5
