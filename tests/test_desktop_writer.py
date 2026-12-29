"""One fixed nonce and one private note authorization, with no external transport."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from urllib.parse import quote

import pytest

from pcp.desktop_data import MAX_MEMORY, DesktopData
from pcp.identifiers import generate_nonce, is_valid_cap, is_valid_nonce, sha256_bytes


@pytest.fixture
def data(tmp_path, clock):
    data = DesktopData(tmp_path / "owner")
    data._store.clock = clock
    return data


def test_limited_writer_and_private_receipt(data):
    private = data.add_memory("Prior decision")
    writer = data.open_note_writer(60)
    cap, nonce = writer.cap, writer.nonce
    assert is_valid_cap(cap) and is_valid_nonce(nonce) and writer.state == 1
    grant = data._store.authenticate_cap(cap, protocol_version="0.5")
    assert grant.allowed_registry().op_names() == ("note/add",)
    assert not grant.can_see_note(int(private))
    assert writer.receipt(nonce) == dict(status=404, code="NOT_FOUND", state=1, id=None, note=None)
    program = "opt/expect/v1/--/note/add/Approved%3A%20437%20%E2%82%AC%0d%0A%2f--%2Fnote%2Fadd%2Ftext"
    expected = dict(
        status=200, code="NOTE_CREATED", state=2, id="2", note="Approved: 437 €\n/--/note/add/text"
    )
    assert writer.execute(nonce, program) == expected
    _, snapshot, receipt = data._store.read_receipt(cap, nonce, protocol_version="0.5")
    assert not snapshot.notes and receipt.program_sha256 == sha256_bytes(program.encode("ascii"))
    assert [slot.target for slot in receipt.slots] == ["note.2"]
    assert data._store.read_object(cap, "note", 2)[2] is None
    data.add_memory("Later change")
    assert writer.receipt(nonce) == dict(expected, code="RECEIPT")
    assert writer.execute(nonce, program) == dict(expected, code="ALREADY_APPLIED")
    for changed in [program.replace("%2f", "%2F"), program.replace("437", "470"), program.split("/--/")[1]]:
        conflict = writer.execute(nonce, changed)
        assert conflict["status"] == 409 and conflict["code"] == "NONCE_REUSE"
        assert conflict["note"] is conflict["id"] is None
    assert len(data.memories()) == 3
    writer.close()
    writer.close()
    assert data._store.authenticate_cap(cap) is None
    assert writer.receipt(nonce)["status"] == writer.execute(nonce, program)["status"] == 404
    assert data.memories()[1]["text"] == expected["note"]


def test_reject_other_programs_directives_nonces_and_writer_disclosure(data):
    writer = data.open_note_writer(300)
    nonce = writer.nonce
    wrong = generate_nonce()
    assert writer.execute(wrong, "note/add/other")["status"] == 404
    for program in [
        "",
        None,
        b"note/add/bytes",
        "note/add/€",
        "note/add/%FF",
        "note/add/%",
        "note/add/%09%20",
        "note/add/%00",
        "note/add/%7F",
        "note/add/%2E%2E",
        "note/add/%2D%2D",
        "note/add/one/two",
        "note/add/abc/--/note/add/def",
        "note/add/abc/--/task/add/b",
        "note/read/1",
        "note/search/x",
        "mem/set/key/value",
        "task/add/t",
        "note/stage_delete/1",
        "opt/lenient/--/note/add/x",
        "opt/view/receipt/--/note/add/x",
        "opt/by/Fake/--/note/add/x",
        "opt/expect/v01/--/note/add/x",
        "opt/dry_run/--/opt/dry_run/--/note/add/x",
        "opt/dry_run/--/task/add/x",
        "note/add/start" + writer.cap + "end",
        "opt/dry_run/--/note/add/" + "".join(f"%{ord(c):02X}" for c in writer.cap),
        "note/add/" + quote("ü" * (MAX_MEMORY // 2 + 1)),
    ]:
        answer = writer.execute(nonce, program)
        assert answer["status"] in (400, 414, 422)
        assert answer["note"] is answer["id"] is None and writer.cap not in str(answer)
    assert data.memories() == []
    assert writer.receipt(nonce)["status"] == 404
    message = "ü" * (MAX_MEMORY // 2)
    result = writer.execute(nonce, "note/add/" + quote(message, safe=""))
    assert result == dict(status=200, code="NOTE_CREATED", state=1, id="1", note=message)
    assert writer.receipt(wrong)["status"] == 404
    assert writer.execute(wrong, "note/add/another")["status"] == 404
    assert data.memories() == [dict(id="1", text=message)]


def test_dry_runs_do_not_consume_authorization_or_allocate_an_id(data):
    data._store.set_workspace_config(data._wid, {"expect_policy": "all"})
    writer = data.open_note_writer(300)
    for prefix in ["opt/dry_run/--/", "opt/expect/v0/--/opt/dry_run/--/", "opt/dry_run/--/opt/expect/v0/--/"]:
        result = writer.execute(writer.nonce, prefix + "note/add/43%0d%25%20euro")
        assert result == dict(status=200, code="DRY_RUN", state=0, id=None, note="43\n% euro")
        assert writer.receipt(writer.nonce)["status"] == 404
    assert writer.execute(writer.nonce, "opt/expect/v2/--/note/add/470")["code"] == "VERSION_CONFLICT"
    assert data.memories() == []
    unguarded = "note/add/437%0Aeuros"
    result = writer.execute(writer.nonce, unguarded)
    assert result["id"] == "1" and result["note"] == "437\neuros"
    receipt = data._store.read_receipt(writer.cap, writer.nonce)[2]
    assert receipt.program_sha256 == sha256_bytes(unguarded.encode())
    assert writer.execute(writer.nonce, "opt/expect/v0/--/" + unguarded)["code"] == "NONCE_REUSE"


def test_atomic_guard_rejects_stale_and_rebased_writes(data, monkeypatch):
    writer = data.open_note_writer(300)
    other = DesktopData(data._home)
    execute = data._store.execute_batch

    def race(**args):
        monkeypatch.setattr(data._store, "execute_batch", execute)
        other.add_memory("Concurrent edit")
        return execute(**args)

    monkeypatch.setattr(data._store, "execute_batch", race)
    for prefix in ["", "opt/expect/v0/--/", "opt/expect/v1/--/", "opt/dry_run/--/"]:
        result = writer.execute(writer.nonce, prefix + "note/add/437")
        assert result == dict(status=409, code="VERSION_CONFLICT", state=1, id=None, note=None)
    assert writer.receipt(writer.nonce)["status"] == 404
    assert data.memories() == [dict(id="1", text="Concurrent edit")]


@pytest.mark.parametrize("when", ["before", "after"])
def test_same_intent_recovers_after_lost_response(data, monkeypatch, when):
    writer = data.open_note_writer(300)
    program = "note/add/437"
    execute = data._store.execute_batch

    def disconnect(**args):
        monkeypatch.setattr(data._store, "execute_batch", execute)
        if when == "after":
            execute(**args)
        raise sqlite3.OperationalError("Lost connection")

    monkeypatch.setattr(data._store, "execute_batch", disconnect)
    assert writer.execute(writer.nonce, program)["code"] == "UNVERIFIED"
    assert writer.execute(writer.nonce, "note/add/470")["code"] == "NONCE_REUSE"
    if when == "after":
        assert writer.receipt(writer.nonce)["note"] == "437"
    recovered = writer.execute(writer.nonce, program)
    assert recovered["code"] == ("ALREADY_APPLIED" if when == "after" else "NOTE_CREATED")
    assert data.memories() == [dict(id="1", text="437")]


def test_simultaneous_identical_and_different_decisions(data):
    writer = data.open_note_writer(60)
    values = ["437", "470"] * 5
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(lambda value: writer.execute(writer.nonce, "note/add/" + value), values))
    assert sum(r["code"] == "NOTE_CREATED" for r in results) == 1
    assert sum(r["code"] == "ALREADY_APPLIED" for r in results) == 4
    assert sum(r["code"] == "NONCE_REUSE" for r in results) == 5
    assert len(data.memories()) == 1
    assert writer.receipt(writer.nonce)["note"] == data.memories()[0]["text"]


@pytest.mark.parametrize("fault", ["revoke", "expire", "edit", "delete", "missing", "wrong_digest"])
def test_missing_permission_or_proof_never_returns_or_recreates_note(data, clock, fault):
    writer = data.open_note_writer(60)
    program = "note/add/437"
    assert writer.execute(writer.nonce, program)["status"] == 200
    if fault == "revoke":
        data._store.revoke_grant(str(data._store.authenticate_cap(writer.cap).id))
    elif fault == "expire":
        clock.advance(60)
    elif fault == "edit":
        data.update_memory("1", "Private correction")
    elif fault == "delete":
        data.remove_memory("1")
    else:
        with closing(data._store._connect()) as db:
            if fault == "missing":
                db.execute("DELETE FROM receipts")
            else:
                db.execute("UPDATE receipts SET program_sha256='wrong'")
    previous = data.memories()
    for result in [writer.receipt(writer.nonce), writer.execute(writer.nonce, program)]:
        assert result["status"] == (404 if fault in ("revoke", "expire") else 503)
        assert result["note"] is result["id"] is None
    assert data.memories() == previous


def test_no_expired_or_permanent_writer(data, clock):
    for bad in [0, -1, None, False, 3601]:
        with pytest.raises(ValueError):
            data.open_note_writer(bad)
    writer = data.open_note_writer(1)
    clock.advance(1)
    assert writer.execute(writer.nonce, "note/add/437")["status"] == 404
    assert data.memories() == []


def test_confirmed_conflict_after_an_interrupted_attempt_has_no_receipt(data, monkeypatch):
    writer = data.open_note_writer(60)
    with monkeypatch.context() as context:

        def interrupted(**kwargs):
            raise sqlite3.OperationalError("Closed before execution")

        context.setattr(data._store, "execute_batch", interrupted)
        assert writer.execute(writer.nonce, "note/add/437")["code"] == "UNVERIFIED"
    data.add_memory("Separate change")
    assert writer.execute(writer.nonce, "note/add/437")["code"] == "VERSION_CONFLICT"
    assert writer.receipt(writer.nonce)["status"] == 404
    assert data.memories() == [dict(id="1", text="Separate change")]
