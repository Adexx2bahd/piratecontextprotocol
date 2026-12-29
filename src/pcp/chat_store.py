"""Owner-only handoff of one web chat draft to the workspace executor."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from urllib.parse import quote

from pcp.config import Settings
from pcp.identifiers import generate_cap, generate_nonce, is_valid_cap, sha256_bytes
from pcp.nbl.compiler import NAME_RE, VERSION_RE, compile_program
from pcp.nbl.registry import STANDARD_REGISTRY
from pcp.nbl.types import MAX_INT64, Limits
from pcp.storage import GrantRecord, GrantScope, Storage, WorkspaceSnapshot, _is_busy_error, epoch_to_iso

FIELDS = {"note/add": "note", "task/add": "task", "mem/set": "memory"}
CREATED = {"note/add": "NOTE_CREATED", "task/add": "TASK_CREATED", "mem/set": "MEMORY_APPENDED"}


def _permissions(row):
    op = row["operation"]
    modules = ("core.write", "nbl.batch", "std." + FIELDS[op], "core.attribution")
    scope = GrantScope(
        allowed_ops=frozenset({op}),
        allowed_note_ids=frozenset(),
        allowed_task_ids=frozenset(),
        allowed_memory_keys=frozenset({row["memory_key"]}) if op == "mem/set" else frozenset(),
    )
    return modules, scope


class ChatError(Exception):
    def __init__(self, status_code: int, detail: str, current_state: str | None = None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.current_state = current_state


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return obj


def _draft(raw: str, request_id: str, field: str) -> tuple[int, str] | None:
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
        if data is None:
            return None
        if not isinstance(data, dict) or set(data) != {"v", "request_id", "base_state", field}:
            raise ValueError
        state, text = data["base_state"], data[field]
        if (
            type(data["v"]) is not int
            or data["v"] != 1
            or data["request_id"] != request_id
            or not isinstance(state, str)
            or not state.startswith("v")
            or not VERSION_RE.fullmatch(state[1:])
            or int(state[1:]) > MAX_INT64
            or not isinstance(text, str)
            or not text.strip()
        ):
            raise ValueError
        text.encode("utf-8", "strict")
        return int(state[1:]), text
    except (TypeError, ValueError, RecursionError):
        raise ChatError(422, "Expected one valid draft for this request or null.") from None


def _program(row, version: int, text: str) -> bytes:
    op = row["operation"]
    target = row["memory_key"] + "/" if op == "mem/set" else ""
    return f"opt/expect/v{version}/--/{op}/{target}{quote(text, safe='')}".encode("ascii")


def _memory_access(db, grant: GrantRecord, key: str):
    section = grant.scope.landing.section("memory") if grant.scope.landing else None
    if (
        not NAME_RE.fullmatch(key)
        or not section
        or section.mode != "pick"
        or key not in section.ids
        or not grant.can_see_memory(key)
        or not db.execute(
            "SELECT 1 FROM memory_revisions WHERE workspace_id=? AND key=? LIMIT 1", (grant.workspace_id, key)
        ).fetchone()
    ):
        raise ChatError(403, "Select an existing, accessible memory key.")


def _scope(grant: GrantRecord) -> str:
    return sha256_bytes(json.dumps([grant.modules, grant.scope.to_json()]).encode())


def _check_version(row, version: int, current: int):
    if (
        version != current
        or version < row["min_version"]
        or (row["mode"] == "copy" and version != row["min_version"])
    ):
        raise ChatError(409, "Workspace changed. Start a new handoff.", f"v{current}")


class ChatStore:
    def __init__(self, store: Storage, cfg: Settings):
        self.store = store
        self.limits = Limits(cfg.max_batch_ops, cfg.max_text_bytes, cfg.max_registered_bytes)

    @contextmanager
    def _transaction(self, *, write=False):
        try:
            with closing(self.store._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        except sqlite3.OperationalError as exc:
            if _is_busy_error(exc):
                raise ChatError(503, "Workspace busy. Check the request status before retrying.") from None
            raise

    @staticmethod
    def _request(db, wid: int, request_id: str):
        row = db.execute(
            "SELECT * FROM chat_requests WHERE request_id=? AND workspace_id=?", (request_id, wid)
        ).fetchone()
        if row is None:
            raise ChatError(404, "Unknown request.")
        return row

    def _reader(self, db, row, now: float) -> GrantRecord:
        grant = self.store._lookup_active_grant_by_id(db, row["read_grant_id"], now_ts=now)
        if (
            grant is None
            or row["expires_at"] <= now
            or grant.workspace_id != row["workspace_id"]
            or grant.protocol_version != "0.5"
            or _scope(grant) != row["read_scope"]
        ):
            raise ChatError(410, "Read access changed or expired. Start a new handoff.")
        if row["operation"] == "mem/set":
            _memory_access(db, grant, row["memory_key"])
        return grant

    def _by_cap(self, db, cap: str) -> GrantRecord:
        if is_valid_cap(cap):
            grant = self.store._lookup_active_grant(
                db, cap, now_ts=self.store.clock(), protocol_version="0.5"
            )
            if grant is not None:
                return grant
        raise ChatError(404, "Read access unavailable.")

    @staticmethod
    def _metadata(row) -> dict:
        return dict(
            request_id=row["request_id"],
            grant_id=row["read_grant_id"],
            mode=row["mode"],
            operation=row["operation"],
            memory_key=row["memory_key"],
            expires=row["expires_at"],
            base_state=f"v{row['min_version']}",
        )

    def start(
        self, *, wid: int, cap: str, mode: str, operation: str = "note/add", memory_key: str = ""
    ) -> tuple[dict, GrantRecord, WorkspaceSnapshot]:
        if operation not in FIELDS or (operation != "mem/set" and memory_key):
            raise ChatError(422, "Invalid draft type or target.")
        if mode not in ("url", "copy"):
            raise ChatError(422, "Choose a link or copied context.")
        with self._transaction(write=True) as db:
            grant = self._by_cap(db, cap)
            if (
                grant.workspace_id != wid
                or grant.scope.app
                or "core.read" not in grant.module_set
                or {"core.write", "core.history", "core.programs"} & grant.module_set
                or grant.expires_at is None
            ):
                raise ChatError(403, "Use a temporary read-only grant for this workspace.")
            if operation == "mem/set":
                _memory_access(db, grant, memory_key)
            snap = self.store._build_snapshot(db, wid, grant=grant, entry=True)
            request_id = secrets.token_urlsafe(16)
            db.execute(
                "UPDATE chat_requests SET review_text=NULL WHERE review_text IS NOT NULL AND expires_at<=?",
                (self.store.clock(),),
            )
            db.execute(
                """INSERT INTO chat_requests
                   (request_id,workspace_id,read_grant_id,read_scope,min_version,expires_at,mode,operation,memory_key)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    request_id,
                    wid,
                    grant.id,
                    _scope(grant),
                    snap.workspace.version,
                    grant.expires_at,
                    mode,
                    operation,
                    memory_key,
                ),
            )
            return self._metadata(self._request(db, wid, request_id)), grant, snap

    def active(self, *, request_id: str, cap: str) -> tuple[dict, GrantRecord, WorkspaceSnapshot]:
        with self._transaction() as db:
            grant = self._by_cap(db, cap)
            row = self._request(db, grant.workspace_id, request_id)
            if row["read_grant_id"] != grant.id:
                raise ChatError(404, "Unknown request.")
            self._reader(db, row, self.store.clock())
            snap = self.store._build_snapshot(db, grant.workspace_id, grant=grant, entry=True)
            return self._metadata(row), grant, snap

    def preview(self, *, wid: int, request_id: str, draft: str) -> dict:
        with self._transaction(write=True) as db:
            row = self._request(db, wid, request_id)
            self._reader(db, row, self.store.clock())
            if row["writer_id"] is not None:
                raise ChatError(409, "This request was already confirmed. Check its status.")
            current = self.store._get_workspace_locked(db, wid).version
            if row["base_version"] is not None:
                _check_version(row, row["base_version"], current)
            field = FIELDS[row["operation"]]
            parsed = _draft(draft, request_id, field)
            if parsed is None:
                db.execute(
                    "UPDATE chat_requests SET review_id=NULL,base_version=NULL,review_text=NULL WHERE request_id=?",
                    (request_id,),
                )
                return dict(status="empty", request_id=request_id)
            version, text = parsed
            _check_version(row, version, current)
            modules, scope = _permissions(row)
            registry = STANDARD_REGISTRY.filter_by_modules(set(modules), allowed_ops=scope.allowed_ops)
            result = compile_program(_program(row, version, text), registry, self.limits)
            if result.diagnostic:
                raise ChatError(422, f"Invalid draft. {result.diagnostic.code}")
            review_id = secrets.token_urlsafe(16)
            db.execute(
                "UPDATE chat_requests SET review_id=?,base_version=?,review_text=? WHERE request_id=?",
                (review_id, version, text, request_id),
            )
            return dict(
                status="review",
                request_id=request_id,
                review_id=review_id,
                base_state=f"v{version}",
                operation=row["operation"],
                memory_key=row["memory_key"],
                **{field: text},
            )

    def _bind(self, wid: int, request_id: str, review_id: str):
        """Freeze one intent before execution. Retrying must never mint another writer or nonce."""
        with self._transaction(write=True) as db:
            row = self._request(db, wid, request_id)
            if not review_id or row["review_id"] != review_id:
                raise ChatError(409, "Review the current draft before confirming.")
            if row["writer_id"] is not None:
                return
            now = self.store.clock()
            self._reader(db, row, now)
            _check_version(row, row["base_version"], self.store._get_workspace_locked(db, wid).version)
            modules, scope = _permissions(row)
            writer = self.store._insert_grant(
                db,
                wid,
                cap=generate_cap(),
                label="Cockpit " + FIELDS[row["operation"]],
                protocol_version="0.5",
                modules=modules,
                scope=scope,
                expires_at=row["expires_at"],
                created_at=epoch_to_iso(now),
            )
            digest = sha256_bytes(_program(row, row["base_version"], row["review_text"]))
            db.execute(
                "UPDATE chat_requests SET writer_id=?,nonce=?,program_sha256=? WHERE request_id=?",
                (writer, generate_nonce(), digest, request_id),
            )

    def _writer(self, db, row, now: float) -> GrantRecord:
        grant = self.store._lookup_active_grant_by_id(db, row["writer_id"], now_ts=now)
        if (
            grant is None
            or grant.workspace_id != row["workspace_id"]
            or grant.protocol_version != "0.5"
            or (grant.modules, grant.scope) != _permissions(row)
        ):
            raise ChatError(403, "Permission to save this draft is no longer available.")
        return grant

    def _proof(self, db, row) -> dict | None:
        """Owner-only readback. None means a bound attempt with no commit to verify yet."""
        rec = db.execute(
            "SELECT * FROM receipts WHERE workspace_id=? AND grant_id=? AND nonce=?",
            (row["workspace_id"], row["writer_id"], row["nonce"]),
        ).fetchone()
        unknown = dict(status="unverified", request_id=row["request_id"])
        if rec is None:
            return None if row["review_text"] is not None else unknown
        try:
            receipt = self.store._row_to_receipt(rec)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return unknown
        if (
            receipt.program_sha256 != row["program_sha256"]
            or receipt.result != "OK"
            or receipt.code != "BATCH_EXECUTED"
            or receipt.total_count != 1
            or receipt.ok_count != 1
            or receipt.executed_state != row["base_version"] + 1
            or len(receipt.slots) != 1
        ):
            return unknown
        slot = receipt.slots[0]
        op = row["operation"]
        field = FIELDS[op]
        if slot.slot != 1 or slot.status != "OK" or slot.op != op or slot.code != CREATED[op]:
            return unknown
        if op == "mem/set":
            key = row["memory_key"]
            rev = slot.meta.get("rev", "")
            if slot.target != f"mem.{key}" or not re.fullmatch(r"[1-9][0-9]{0,18}", rev):
                return unknown
            saved = db.execute(
                "SELECT content FROM memory_revisions WHERE workspace_id=? AND key=? AND revision=?",
                (row["workspace_id"], key, rev),
            ).fetchone()
            target = {"memory_key": key, "revision": int(rev)}
        else:
            if not re.fullmatch(field + r"\.[1-9][0-9]{0,18}", slot.target):
                return unknown
            obj_id = int(slot.target.split(".")[1])
            if obj_id > MAX_INT64:
                return unknown
            sql = (
                "SELECT content FROM notes WHERE workspace_id=? AND id=? AND deleted=0"
                if op == "note/add"
                else "SELECT title FROM tasks WHERE workspace_id=? AND id=? AND deleted=0"
            )
            saved = db.execute(sql, (row["workspace_id"], obj_id)).fetchone()
            target = {field + "_id": obj_id}
        if (
            saved is None
            or sha256_bytes(_program(row, row["base_version"], saved[0])) != row["program_sha256"]
        ):
            return unknown
        return dict(
            status="verified",
            request_id=row["request_id"],
            operation=op,
            state=f"v{receipt.executed_state}",
            **target,
            **{field: saved[0]},
        )

    def confirm(self, *, wid: int, request_id: str, review_id: str) -> dict:
        self._bind(wid, request_id, review_id)
        with self._transaction(write=True) as db:
            row = self._request(db, wid, request_id)
            proof = self._proof(db, row)
            if proof is not None:
                return proof
            writer = self._writer(db, row, self.store.clock())
            program = _program(row, row["base_version"], row["review_text"])
            result = compile_program(program, writer.allowed_registry(), self.limits)
            if not result.plan or sha256_bytes(program) != row["program_sha256"]:
                raise ChatError(409, "The confirmed draft could not be validated.")

            def authorize(now):
                self._reader(db, row, now)
                grant = self._writer(db, row, now)
                # Consume the grant and erase the draft in the same commit as the write and receipt.
                db.execute(
                    "UPDATE grants SET revoked=1,revoked_at=? WHERE id=?", (epoch_to_iso(now), grant.id)
                )
                db.execute("UPDATE chat_requests SET review_text=NULL WHERE request_id=?", (request_id,))
                return grant

            outcome = self.store._execute_as(
                db, authorize=authorize, nonce=row["nonce"], program_bytes=program, plan=result.plan
            )
            if outcome.code == "VERSION_CONFLICT":
                _check_version(row, row["base_version"], outcome.current_state)
            if outcome.result != "OK":
                raise ChatError(outcome.http_status, f"Could not save this draft. {outcome.code}")
        return self.status(wid=wid, request_id=request_id)

    def status(self, *, wid: int, request_id: str) -> dict:
        with self._transaction() as db:
            row = self._request(db, wid, request_id)
            if row["writer_id"] is not None:
                proof = self._proof(db, row)
                if proof is not None:
                    return proof
            now = self.store.clock()
            try:
                self._reader(db, row, now)
                if row["writer_id"] is not None:
                    self._writer(db, row, now)
            except ChatError:
                return dict(status="expired", request_id=request_id)
            if row["review_id"] is None:
                return dict(status="pending", request_id=request_id)
            current = self.store._get_workspace_locked(db, wid).version
            if row["base_version"] != current:
                return dict(status="conflict", request_id=request_id, current_state=f"v{current}")
            return dict(
                status="unverified" if row["writer_id"] is not None else "review",
                request_id=request_id,
                review_id=row["review_id"],
                operation=row["operation"],
                memory_key=row["memory_key"],
                **{FIELDS[row["operation"]]: row["review_text"]},
                base_state=f"v{row['base_version']}",
            )
