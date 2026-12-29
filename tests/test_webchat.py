"""Synthetic browser handoff. The simulated agent sees only the prompt and public responses."""

import json
import re
import secrets
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from test_admin import ORIGIN, ROOT, sign_in

from pcp.app import create_app
from pcp.cockpit import make_cockpit
from pcp.cockpit.account import Owner
from pcp.config import Settings
from pcp.identifiers import generate_nonce
from pcp.storage import Storage

API = "/_cockpit/chat/"
LOCAL = {"X-PCP-Cockpit": "1"}
MARKDOWN = {"Accept": "text/markdown"}


@pytest.fixture
def project(tmp_path, clock):
    # Force NOTES and NEXT_PAGE into MORE.
    cfg = Settings(
        db_path=tmp_path / "webchat.db",
        public_base_origin=ORIGIN,
        mount_prefix="/pcp/0.4",
        max_next_actions=1,
        handover_links=False,
    )
    store = Storage(cfg.db_path, clock=clock)
    wid = store.create_workspace(slug="fjord", name="Fjord", initial_version=12).id
    values = {i: secrets.token_hex(8) for i in range(1, 13)}
    with closing(store._connect()) as db:
        db.executemany(
            """INSERT INTO notes(workspace_id,id,content,created_at,updated_at)
               VALUES (?,?,?,'2026-12-01','2026-12-01')""",
            [(wid, i, "Fjord " + marker) for i, marker in values.items()],
        )
        db.execute("INSERT INTO memory_revisions VALUES (?, 'budget', 1, '400', '2026-12-01')", (wid,))
    store.set_next_id(wid, "note", 13)
    with TestClient(make_cockpit(cfg, store), base_url=ORIGIN) as owner:
        yield owner, store, cfg, wid, values


def start_form(wid, *, selected=(), section="notes", mode="url", state="v12", **options):
    source = {"name": section, "count": 5}
    if selected:
        source.update(mode="pick", ids=list(map(str, selected)))
    draft = {
        "access": "selected" if selected else "read",
        "label": "Synthetic",
        "ttl": 3600,
        "layout": {"sections": [source]},
    }
    return dict(wid=wid, mode=mode, draft=json.dumps(draft), reviewed_state=state, **options)


def post(owner, action, data):
    response = owner.post(API + action, data=data, headers=LOCAL)
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def read(client, url):
    response = client.get(url, headers=MARKDOWN)
    assert response.status_code == 200
    assert "core.write" not in response.text and "· WRITE" not in response.text
    return response.text


def links(page):
    return dict(re.findall(r"^- (\w+) · [^\n]*? · READ <(https://[^>]+)>", page, re.M))


def reply(session, **fields):
    return json.dumps(
        {"v": 1, "request_id": session["request_id"], "base_state": session["base_state"], **fields}
    )


def test_one_start_link_refresh_and_all_pages(project):
    owner, store, cfg, wid, values = project
    session = post(owner, "start", start_form(wid))
    message = session["message"]
    assert re.findall(r"https?://\S+", message) == [session["url"]]
    assert session["request_id"] in message and "v12" in message and "REFRESH" in message
    assert all(value not in message for value in values.values())
    with TestClient(create_app(cfg, storage=store), base_url=ORIGIN) as reader:
        assert reader.post(API + "confirm", headers=LOCAL, data={"wid": wid}).status_code == 405
        assert reader.head(session["url"]).status_code == 200
        first = read(reader, session["url"])
        assert "COVERAGE: PARTIAL" in first
        fresh = read(reader, links(first)["REFRESH"])
        assert "NOTES" in links(fresh.split("## MORE")[1])
        address = links(fresh)["NOTES"]
        for page_ids, marker in [([12, 11, 10, 9, 8], 10), ([7, 6, 5, 4, 3], 5), ([2, 1], 1)]:
            page = read(reader, address)
            assert "STATE: v12" in page
            assert list(map(int, re.findall(r"^note\.(\d+) \|", page, re.M))) == page_ids
            assert all((values[n] in page) == (n == marker) for n in (10, 5, 1))
            detail = read(reader, links(page)[f"NOTE_{marker}"])
            assert values[marker] in detail
            if marker != 1:
                address = links(page.split("## MORE")[1])["NEXT_PAGE"]
            else:
                assert "NEXT_PAGE" not in links(page)
        # A reader without executable links can ask the owner for the exact missing page.
        limited = reader.get(session["url"], headers={"User-Agent": "GoogleAgent-URLContext", **MARKDOWN})
        assert limited.status_code == 200 and values[10] in limited.text and not links(limited.text)
    assert store.get_workspace_version(wid) == 12


def test_selected_only_review_and_new_chat(project):
    owner, store, cfg, wid, values = project
    s = post(owner, "start", start_form(wid, selected=[10, 1]))
    ref = {"wid": wid, "request_id": s["request_id"]}
    base = cfg.normalized_prefix_v05 + "/" + s["cap"]
    assert values[10] in s["context"] and values[5] not in s["context"]
    with TestClient(create_app(cfg, storage=store), base_url=ORIGIN) as reader:
        assert values[5] not in read(reader, s["url"])
        assert reader.get(base + "/read/note/5").status_code == 404
        search = read(reader, base + "/n/" + generate_nonce() + "/b/note/search/Fjord")
        assert "note.10" in search and "note.5" not in search and values[5] not in search
        assert reader.get(base + "/n/" + generate_nonce() + "/b/note/add/470").status_code >= 400
        assert post(owner, "preview", dict(**ref, draft="null"))["status"] == "empty"
        note = "The approved limit is 437 euros."
        review = post(owner, "preview", dict(**ref, draft=reply(s, note=note)))
        assert review["note"] == note and review["base_state"] == "v12"
        args = dict(**ref, review_id=review["review_id"])
        for request in [owner.get, owner.head]:
            assert request(API + "confirm", params=args, headers=LOCAL).status_code == 405
        for headers in [{}, {**LOCAL, "Sec-Fetch-Site": "cross-site"}]:
            assert owner.post(API + "confirm", data=args, headers=headers).status_code == 403
        assert owner.post(API + "confirm", data=dict(**args, nonce="new"), headers=LOCAL).status_code == 422
        assert reader.head(s["url"]).status_code == 200
        read(reader, links(read(reader, s["url"]))["REFRESH"])
        assert store.get_workspace_version(wid) == 12
        proof = post(owner, "confirm", args)
        assert proof == post(owner, "confirm", args) == post(owner, "status", ref)
        assert proof["status"] == "verified" and proof["note_id"] == 13 and proof["state"] == "v13"
        assert note not in read(reader, s["url"])
        assert reader.get(base + "/read/note/13").status_code == 404
    new = post(owner, "start", start_form(wid, selected=[13], state="v13"))
    assert new["cap"] != s["cap"] and new["request_id"] != s["request_id"]
    with TestClient(create_app(cfg, storage=store), base_url=ORIGIN) as reader:
        page = read(reader, new["url"])
        assert "STATE: v13" in page and "note.13 | " + note in page


def test_copy_context_and_refuse_mixed_pages(project):
    owner, store, _, wid, values = project
    s = post(owner, "start", start_form(wid, mode="copy"))
    assert "url" not in s and "message" not in s
    assert all(token not in s["offline"] + s["context"] for token in (s["cap"], "https://"))
    assert values[10] in s["context"] and values[5] not in s["context"]
    ref = dict(wid=wid, request_id=s["request_id"])
    args = dict(**ref, cap=s["cap"], collection="notes")
    first = post(owner, "context", args)
    assert first["before"] == 8 and first["state"] == "v12"
    missing = post(owner, "context", dict(**args, before=first["before"]))
    assert values[5] in missing["context"] and missing["before"] == 3 and s["cap"] not in missing["context"]
    review = post(owner, "preview", dict(**ref, draft=reply(s, note="437")))
    store.set_workspace_version(wid, 13)
    for action, data in [
        ("context", dict(**args, before=missing["before"])),
        ("confirm", dict(**ref, review_id=review["review_id"])),
    ]:
        result = owner.post(API + action, headers=LOCAL, data=data)
        assert result.status_code == 409 and "v13" in result.json()["detail"]
    assert post(owner, "status", ref)["status"] == "conflict"
    assert store.get_workspace_version(wid) == 13


@pytest.mark.parametrize(
    "operation,field,key,selected",
    [("task/add", "task", "", ["10"]), ("mem/set", "memory", "budget", ["budget"])],
)
def test_other_explicit_intents(project, operation, field, key, selected):
    owner, store, _, wid, _ = project
    if key:
        bad = start_form(wid, operation=operation, memory_key=key)
        assert owner.post(API + "start", headers=LOCAL, data=bad).status_code == 422
    s = post(
        owner,
        "start",
        start_form(
            wid, operation=operation, memory_key=key, selected=selected, section="memory" if key else "notes"
        ),
    )
    assert f'"{field}":' in s["message"]
    ref = dict(wid=wid, request_id=s["request_id"])
    assert (
        owner.post(API + "preview", headers=LOCAL, data=dict(**ref, draft=reply(s, note="437"))).status_code
        == 422
    )
    text = "437 euros" if key else "Confirm the budget"
    review = post(owner, "preview", dict(**ref, draft=reply(s, **{field: text})))
    assert review[field] == text and review["operation"] == operation
    args = dict(**ref, review_id=review["review_id"])
    proof = post(owner, "confirm", args)
    assert proof["status"] == "verified" and proof[field] == text
    assert (proof["memory_key"] == "budget" and proof["revision"] == 2) if key else proof["task_id"] == 1
    assert store.get_workspace_version(wid) == 13


def test_web_admin_requires_session_origin_and_csrf(project):
    _, store, cfg, wid, _ = project
    password = secrets.token_urlsafe(30)
    Owner(cfg.db_path, store.clock).set_password(password, username="owner")
    path = ROOT + "_cockpit/chat/"
    with TestClient(create_app(cfg, storage=store), base_url=ORIGIN) as c:
        data = start_form(wid, mode="copy", selected=[1])
        assert c.post(path + "start", data=data, headers={"Origin": ORIGIN}).status_code == 401
        headers, _ = sign_in(c, password)
        s = c.post(path + "start", data=data, headers=headers).json()
        ref = {"wid": wid, "request_id": s["request_id"]}
        draft = reply(s, note="<i>437</i>")
        review = c.post(path + "preview", data=dict(**ref, draft=draft), headers=headers).json()
        assert review["note"] == "<i>437</i>"
        confirm = dict(**ref, review_id=review["review_id"])
        for wrong in [
            {"Origin": ORIGIN},
            {**headers, "X-PCP-CSRF": "bad"},
            {**headers, "Origin": "https://other.example"},
        ]:
            assert c.post(path + "confirm", headers=wrong, data=confirm).status_code == 403
        assert c.get(path + "confirm", params=confirm).status_code == 405
        assert store.get_workspace_version(wid) == 12
        assert c.post(path + "confirm", headers=headers, data=confirm).json()["status"] == "verified"
        c.cookies.clear()
        assert c.post(path + "status", headers=headers, data=ref).status_code == 401
        assert store.get_workspace_version(wid) == 13


def test_stale_review_refresh_restart_and_revocation(project):
    owner, store, cfg, wid, values = project
    stale = owner.post(API + "start", headers=LOCAL, data=start_form(wid, state="v11"))
    assert stale.status_code == 409 and all(g.revoked for g in store.list_grants())
    session = post(owner, "start", start_form(wid))
    with TestClient(create_app(cfg, storage=store), base_url=ORIGIN) as reader:
        original = read(reader, session["url"])
        assert store.update_note_direct(wid, 10, "revised")
        fresh = read(reader, links(original)["REFRESH"])
        assert "STATE: v13" in fresh and "revised" in fresh and values[10] not in fresh
        first = read(reader, links(fresh)["NOTES"])
        assert store.update_note_direct(wid, 5, "newer")
        second = read(reader, links(first)["NEXT_PAGE"])
        assert "STATE: v14" in second and "newer" in second
        restarted = read(reader, links(second)["REFRESH"])
        assert "STATE: v14" in restarted and "note.12" in restarted
        next_url = links(restarted)["NEXT_PAGE"]
        store.revoke_grant(str(session["grant_id"]))
        denied = reader.get(next_url)
        assert denied.status_code == 404 and "newer" not in denied.text
        ref = dict(wid=wid, request_id=session["request_id"])
        assert post(owner, "status", ref)["status"] == "expired"
        assert (
            owner.post(API + "context", data=dict(**ref, cap=session["cap"]), headers=LOCAL).status_code
            == 404
        )


def test_reject_broader_or_permanent_grants_before_issue(project):
    owner, store, _, wid, _ = project
    data = start_form(wid)
    for option in ({"access": "write"}, {"ttl": 0}, {"history": True}, {"programs": True}):
        body = dict(data, draft=json.dumps(json.loads(data["draft"]) | option))
        assert owner.post(API + "start", headers=LOCAL, data=body).status_code == 422
    assert owner.post(API + "start", headers=LOCAL, data=start_form(wid, selected=[13])).status_code == 409
    assert not store.list_grants()
