"""Private handoff state and the shared PCP write/receipt boundary."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from pcp.chat_store import ChatError, ChatStore
from pcp.config import Settings
from pcp.landing import Landing, Section
from pcp.nbl.registry import PARTIAL_NOTES_V05_MODULES
from pcp.storage import GrantScope, Storage


@pytest.fixture
def env(tmp_path, clock):
    cfg = Settings(db_path=tmp_path / "chat.db")
    store = Storage(cfg.db_path, clock=clock)
    wid = store.create_workspace(slug="fjord", name="Fjord", config={"expect_policy": "all"}).id
    cap, grant = store.create_grant(
        wid,
        protocol_version="0.5",
        modules=PARTIAL_NOTES_V05_MODULES,
        scope=GrantScope(allowed_note_ids=frozenset()),
        ttl_seconds=3600,
    )
    chat = ChatStore(store, cfg)
    data, _, snap = chat.start(wid=wid, cap=cap, mode="url")
    assert data["base_state"] == f"v{snap.workspace.version}" == "v0"
    assert data["grant_id"] == grant.id
    return chat, {"wid": wid, "request_id": data["request_id"]}, cap


def draft(ref, **kwargs):
    return json.dumps({"v": 1, "request_id": ref["request_id"], "base_state": "v0", "note": "437", **kwargs})


def reviewed(chat, ref, **kwargs):
    review = chat.preview(**ref, draft=draft(ref, **kwargs))
    return dict(**ref, review_id=review["review_id"])


def test_validate_one_draft_and_replace_review(env):
    chat, ref, _ = env
    valid = draft(ref)
    for bad in (
        "[]",
        "{}",
        valid + "{}",
        "```" + valid,
        valid[:-1] + ',"note":"more"}',
        draft(ref, v=True),
        draft(ref, v=1.0),
        draft(ref, request_id="other"),
        draft(ref, base_state="v00"),
        draft(ref, base_state="v9223372036854775808"),
        draft(ref, base_state=0),
        draft(ref, note="€" * 341 + "xx"),
        draft(ref, note="\ud800"),
        draft(ref, note="\t"),
        draft(ref, note=437),
        draft(ref, note=None),
        draft(ref, note="x\0y"),
        draft(ref, nonce="never"),
        draft(ref, program="task/add/test"),
    ):
        with pytest.raises(ChatError) as err:
            chat.preview(**ref, draft=bad)
        assert err.value.status_code == 422
    assert chat.status(**ref)["status"] == "pending"
    first = reviewed(chat, ref, note="43")
    second = reviewed(chat, ref, note="470")
    with pytest.raises(ChatError):
        chat.confirm(**first)
    assert chat.preview(**ref, draft="null")["status"] == "empty"
    with pytest.raises(ChatError):
        chat.confirm(**second)
    assert chat.store.get_workspace_version(ref["wid"]) == 0
    assert len(chat.store.list_grants()) == 1
    text = "€" * 341 + "x"
    assert chat.confirm(**reviewed(chat, ref, note=text))["note"] == text


def test_parallel_confirmation_and_private_receipt(env, clock):
    chat, ref, cap = env
    store = chat.store
    text = "<b>437</b>/--/note/add/second \n \t %2F"
    args = reviewed(chat, ref, note=text)
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda _: chat.confirm(**args), range(8)))
    result = results[0]
    assert all(r == result for r in results)
    assert (result["status"], result["note_id"], result["state"], result["note"]) == (
        "verified",
        1,
        "v1",
        text,
    )
    assert chat.status(**ref) == result
    assert store.get_workspace_version(ref["wid"]) == 1
    with closing(store._connect()) as db:
        row = db.execute("SELECT * FROM chat_requests").fetchone()
        assert row["review_text"] is None
        assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM notes").fetchone()[0] == 1
    reader, writer = store.list_grants()
    assert writer.id == row["writer_id"] and writer.revoked
    assert writer.allowed_registry().op_names() == ("note/add",)
    assert not writer.can_see_note(1)
    assert store.read_receipt(cap, row["nonce"])[2] is None
    assert store.read_object(cap, "note", 1)[2] is None
    assert not reader.is_writable
    with pytest.raises(ChatError):
        reviewed(chat, ref, note="try again")
    clock.advance(3600)
    assert chat.confirm(**args) == result


@pytest.mark.parametrize("when", ["before", "after"])
def test_restart_on_lost_response(env, clock, monkeypatch, when):
    chat, ref, _ = env
    args = reviewed(chat, ref)
    original = chat.store._execute_as

    def lose(*a, **kw):
        if when == "after":
            original(*a, **kw)
        raise ConnectionError

    monkeypatch.setattr(chat.store, "_execute_as", lose)
    with pytest.raises(ConnectionError):
        chat.confirm(**args)
    with closing(chat.store._connect()) as db:
        binding = "SELECT writer_id,nonce,program_sha256 FROM chat_requests"
        first = db.execute(binding).fetchone()
        assert all(first)
    fresh = Storage(chat.store.db_path, clock=clock)
    restarted = ChatStore(fresh, Settings(db_path=fresh.db_path))
    assert restarted.status(**ref)["status"] == ("verified" if when == "after" else "unverified")
    assert restarted.confirm(**args)["note_id"] == 1
    with closing(fresh._connect()) as db:
        assert db.execute(binding).fetchone() == first
    assert fresh.get_workspace_version(ref["wid"]) == 1


@pytest.mark.parametrize("fault", ["reader", "writer", "expiry", "scope", "state", "text"])
def test_recheck_binding_between_authorization_and_execution(env, clock, fault):
    chat, ref, _ = env
    args = reviewed(chat, ref)
    chat._bind(**args)
    store = chat.store
    reader, writer = store.list_grants()
    if fault == "reader":
        store.revoke_grant(str(reader.id))
    elif fault == "writer":
        store.revoke_grant(str(writer.id))
    elif fault == "expiry":
        clock.advance(3600)
    elif fault == "state":
        store.set_workspace_version(ref["wid"], 1)
    else:
        with closing(store._connect()) as db:
            if fault == "scope":
                db.execute("UPDATE grants SET scope_json='{}' WHERE id=?", (reader.id,))
            else:
                db.execute("UPDATE chat_requests SET review_text='43'")
    with pytest.raises(ChatError) as exc:
        chat.confirm(**args)
    if fault == "state":
        assert exc.value.status_code == 409 and exc.value.current_state == "v1"
    with closing(store._connect()) as db:
        assert db.execute("SELECT count(*) FROM notes").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0


@pytest.mark.parametrize("damage", ["receipt", "digest", "text", "slot"])
def test_missing_or_changed_proof_never_writes_again(env, damage):
    chat, ref, _ = env
    args = reviewed(chat, ref)
    assert chat.confirm(**args)["status"] == "verified"
    with closing(chat.store._connect()) as db:
        if damage == "receipt":
            db.execute("DELETE FROM receipts")
        elif damage == "slot":
            db.execute("UPDATE receipts SET slots_json='[{}]'")
        elif damage == "digest":
            db.execute("UPDATE receipts SET program_sha256='wrong'")
        else:
            db.execute("UPDATE notes SET content='470'")
    assert chat.status(**ref)["status"] == chat.confirm(**args)["status"] == "unverified"
    assert chat.store.get_workspace_version(ref["wid"]) == 1


def test_request_and_grant_bound_to_workspace(env, clock):
    chat, ref, cap = env
    store = chat.store
    other = store.create_workspace(slug="other", name="Other")
    wrong = dict(ref, wid=other.id)
    foreign = store.create_grant(other.id, protocol_version="0.5", modules=("core.read",), ttl_seconds=60)[0]
    writer = store.create_grant(ref["wid"], protocol_version="0.5", ttl_seconds=60)[0]
    forever = store.create_grant(ref["wid"], protocol_version="0.5", modules=("core.read",))[0]
    another = store.create_grant(ref["wid"], protocol_version="0.5", modules=("core.read",), ttl_seconds=60)[
        0
    ]
    for invalid in [foreign, writer, forever]:
        with pytest.raises(ChatError):
            chat.start(wid=ref["wid"], cap=invalid, mode="url")
    for invalid in [foreign, another, ref["request_id"]]:
        with pytest.raises(ChatError):
            chat.active(request_id=ref["request_id"], cap=invalid)
    with pytest.raises(ChatError):
        chat.preview(**wrong, draft=draft(ref))
    with pytest.raises(ChatError):
        chat.status(**wrong)
    args = reviewed(chat, ref)
    with pytest.raises(ChatError):
        chat.confirm(**wrong, review_id=args["review_id"])
    data, _, _ = chat.start(wid=ref["wid"], cap=cap, mode="copy")
    copy = dict(ref, request_id=data["request_id"])
    new_data, _, _ = chat.start(wid=ref["wid"], cap=another, mode="url")
    fresh = dict(ref, request_id=new_data["request_id"])
    store.set_workspace_version(ref["wid"], 1)
    assert chat.status(**ref)["status"] == "conflict"
    with pytest.raises(ChatError):
        chat.confirm(**args)
    with pytest.raises(ChatError):
        reviewed(chat, copy, base_state="v1")
    original, _, snap = chat.active(request_id=ref["request_id"], cap=cap)
    assert original["base_state"] == "v0" and snap.workspace.version == 1
    with pytest.raises(ChatError):
        reviewed(chat, ref, base_state="v1")
    assert reviewed(chat, fresh, base_state="v1")
    clock.advance(3600)
    with pytest.raises(ChatError):
        chat.active(request_id=ref["request_id"], cap=cap)
    assert chat.status(**ref)["status"] == "expired"


def test_task_uses_only_bound_intent(env):
    chat, ref, cap = env
    wid = ref["wid"]
    for op, key in [("task/done", ""), ("task/add", "fjord"), ("mem/set", "")]:
        with pytest.raises(ChatError):
            chat.start(wid=wid, cap=cap, mode="url", operation=op, memory_key=key)
    data, _, _ = chat.start(wid=wid, cap=cap, mode="copy", operation="task/add")
    ref = dict(wid=wid, request_id=data["request_id"])
    with pytest.raises(ChatError):
        chat.preview(**ref, draft=draft(ref))
    text = "Check estimate/--/note/add/second"
    obj = {"v": 1, "request_id": ref["request_id"], "base_state": "v0", "task": text}
    preview = chat.preview(**ref, draft=json.dumps(obj))
    result = chat.confirm(**ref, review_id=preview["review_id"])
    assert (result["status"], result["task_id"], result["task"]) == ("verified", 1, text)
    assert chat.store.list_grants()[-1].allowed_registry().op_names() == ("task/add",)
    with closing(chat.store._connect()) as db:
        assert tuple(db.execute("SELECT title,status,prio FROM tasks").fetchone()) == (text, "OPEN", "normal")
        assert not db.execute("SELECT 1 FROM notes").fetchone()


def test_memory_requires_explicit_existing_visible_target(env):
    chat, ref, _ = env
    wid = ref["wid"]
    with closing(chat.store._connect()) as db:
        db.execute("INSERT INTO memory_revisions VALUES (?, 'budget', 1, '400', '2026-12-01')", (wid,))

    def share(picked, allowed):
        scope = GrantScope(
            landing=Landing((Section("memory", "pick", ids=picked),)),
            allowed_memory_keys=allowed,
        )
        return chat.store.create_grant(
            wid, protocol_version="0.5", modules=("core.read", "std.memory"), scope=scope, ttl_seconds=3600
        )[0]

    cap = share(("budget", "missing"), frozenset({"budget", "missing"}))
    for wrong, key in [
        (share(("budget",), frozenset()), "budget"),
        (share(("other",), None), "budget"),
        (cap, "missing"),
        (cap, "budget/--/mem/set/other"),
    ]:
        with pytest.raises(ChatError):
            chat.start(wid=wid, cap=wrong, mode="url", operation="mem/set", memory_key=key)
    data, _, _ = chat.start(wid=wid, cap=cap, mode="url", operation="mem/set", memory_key="budget")
    ref = dict(wid=wid, request_id=data["request_id"])
    obj = {"v": 1, "request_id": ref["request_id"], "base_state": "v0", "memory": "437"}
    with pytest.raises(ChatError):
        chat.preview(**ref, draft=json.dumps(dict(obj, memory_key="other")))
    preview = chat.preview(**ref, draft=json.dumps(obj))
    assert preview["memory_key"] == "budget"
    result = chat.confirm(**ref, review_id=preview["review_id"])
    assert result == chat.confirm(**ref, review_id=preview["review_id"])
    assert (result["status"], result["memory_key"], result["memory"], result["revision"]) == (
        "verified",
        "budget",
        "437",
        2,
    )
    writer = chat.store.list_grants()[-1]
    assert writer.allowed_registry().op_names() == ("mem/set",)
    assert writer.scope.allowed_memory_keys == {"budget"}
    assert chat.store.get_workspace_version(wid) == 1
