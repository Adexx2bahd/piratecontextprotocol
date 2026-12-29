"""Private desktop workspace, local file library and one read-only selection at a time."""

from __future__ import annotations

import base64
import codecs
import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from threading import RLock
from urllib.parse import quote

from pcp import desktop_documents as office
from pcp.desktop_fs import file_stamp as _stamp
from pcp.identifiers import generate_nonce, sha256_bytes
from pcp.link import SUFFIXES
from pcp.nbl.compiler import compile_program
from pcp.nbl.types import Limits
from pcp.storage import GrantRecord, GrantScope, Storage, epoch_to_iso

MAX_RAW = 12 * 1024 * 1024
MAX_TEXT = 1024 * 1024
MAX_MEMORY = 16 * 1024
KINDS = ("note", "fact", "preference", "decision", "next")
HISTORY = 8
PAGE_SIZE = 80
MAX_NODES = 10_000
IMAGE_TYPES = {".png", ".jpeg", ".jpg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
TEXT_TYPES = set(SUFFIXES) | {
    ".markdown",
    ".html",
    ".htm",
    ".css",
    ".rtf",
    ".xml",
    ".log",
    ".sql",
    ".swift",
    ".java",
    ".c",
    ".h",
    ".cpp",
    ".cs",
    ".rs",
    ".sh",
    ".go",
    ".tsx",
    ".jsx",
    ".ini",
    ".tex",
    ".srt",
    ".vtt",
}
CHANGED = "This file has changed or is no longer available. Select it again."
INVALID = "This selection is invalid or no longer shared."


class UnverifiedChange(ValueError):
    """A mutation was attempted but the owner could not prove the outcome."""


def _local(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._lock:
            try:
                self._check_storage()
                return method(self, *args, **kwargs)
            except (OSError, sqlite3.Error):
                raise ValueError("Local access failed. Check free space and permissions.") from None
            except UnicodeError:
                raise ValueError("Use valid UTF-8 text.") from None

    return locked


def _unsafe(path, info, *, managed=False):
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        return True
    if managed:
        return False
    return (
        not path.name.strip()
        or path.name.startswith(".")
        or not path.name.isprintable()
        or any(c in path.name for c in ("\\", ":"))
        or getattr(info, "st_file_attributes", 0) & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)
        or getattr(info, "st_flags", 0) & getattr(stat, "UF_HIDDEN", 0)
    )


def _checked(path, *, managed=False, excluded=None):
    for item in (*reversed(path.parents), path):
        if not item.name:
            continue
        info = item.lstat()
        if _unsafe(item, info, managed=managed):
            raise ValueError("Hidden files, links and invalid names cannot be shared.")
        if excluded is not None and os.path.samestat(info, excluded):
            raise ValueError("The app data folder cannot be shared.")


def _prepare_library(path):
    """Check each existing component before creating any missing child beneath it."""
    for item in (*reversed(path.parents), path):
        if not item.name:
            continue
        try:
            info = item.lstat()
        except FileNotFoundError:
            item.mkdir(mode=0o700, exist_ok=True)
            info = item.lstat()
        if not stat.S_ISDIR(info.st_mode) or _unsafe(item, info, managed=True):
            raise ValueError("The app folder is invalid or its path contains a link.")


def _storage_identity(home, *, initializing=False):
    """Pin directories and database, never following an alias to another selection."""
    _checked(home, managed=True)
    identities = []
    for leaf in ("", "uploads", "desktop.db", "desktop.db-wal", "desktop.db-shm", "desktop.db-journal"):
        path = home / leaf
        try:
            info = path.lstat()
        except FileNotFoundError:
            if leaf.startswith("desktop.db-") or (initializing and leaf == "desktop.db"):
                continue
            raise
        directory = leaf in ("", "uploads")
        allowed = (
            stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        )
        if not allowed or _unsafe(path, info, managed=True):
            raise ValueError("The app data location is invalid or contains a link.")
        if not leaf.startswith("desktop.db-"):
            identities.append((info.st_dev, info.st_ino))
    return tuple(identities)


@contextmanager
def _opened(path, expected, *, directory=False, managed=False):
    """Pin each POSIX ancestor. On Windows check all reparse flags and verify the opened file."""
    _checked(path, managed=managed)
    if os.name == "nt" and directory:
        if _stamp(path.lstat()) != expected:
            raise ValueError(CHANGED)
        yield path
        _checked(path)
        if _stamp(path.lstat()) != expected:
            raise ValueError(CHANGED)
        return
    if os.name == "nt":
        fd = os.open(path, os.O_RDONLY | os.O_BINARY)
    else:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path.anchor, flags | os.O_DIRECTORY)
    try:
        if os.name != "nt":
            for i, part in enumerate(path.parts[1:], 1):
                is_folder = directory or i < len(path.parts) - 1
                next_fd = os.open(part, flags | (os.O_DIRECTORY if is_folder else 0), dir_fd=fd)
                os.close(fd)
                fd = next_fd
        opened = os.fstat(fd)
        if _stamp(opened) != expected:
            raise ValueError(CHANGED)
        _checked(path, managed=managed)
        yield fd
        after = os.fstat(fd)
        if (
            after.st_ctime_ns != opened.st_ctime_ns
            or _stamp(after) != expected
            or _stamp(path.lstat()) != expected
        ):
            raise ValueError(CHANGED)
        _checked(path, managed=managed)
    finally:
        os.close(fd)


def _kind(name):
    suffix = Path(name).suffix.lower()
    if suffix in IMAGE_TYPES:
        return "image"
    if suffix == ".pdf":
        return "pdf"
    if suffix in office.EXTENSIONS:
        return "office"
    if suffix in TEXT_TYPES:
        return "text"
    return "file"


@dataclass(frozen=True)
class _File:
    key: str
    name: str
    path: Path
    stamp: tuple
    managed: bool = False

    def info(self):
        return dict(id=self.key, name=self.name, size=self.stamp[2], kind=_kind(self.name))

    @contextmanager
    def open(self):
        try:
            with _opened(self.path, self.stamp, managed=self.managed) as fd:
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    yield stream
        except OSError:
            raise ValueError(CHANGED) from None


@dataclass
class _Node:
    name: str = ""
    parent: str = "root"
    item: _File | None = None
    children: dict[str, str] = field(default_factory=dict)


def _safe_text(value):
    return "".join(c if c.isprintable() or c in "\n\t" else "�" for c in value)


def _fragments(text):
    """Keep located search matches and the document preview on the same pages."""
    count = used = current = 0
    for number, line in enumerate(text.splitlines(), 1):
        for start in range(0, max(1, len(line)), 4096):
            piece = line[start : start + 4096]
            if count >= 300 or used + len(piece) > 32768:
                count = used = 0
                current += 1
            yield current, number, start, piece
            count += 1
            used += len(piece)


def _excerpt(text, page):
    """Preserve source line numbers and split long lines into bounded fragments."""
    rows = []
    for current, number, start, piece in _fragments(text):
        if current > page:
            return rows, True
        if current == page:
            offset = f"+{start}" if start else ""
            rows.append(f"{number}{offset} │ {_safe_text(piece)}")
    if page and not rows:
        raise ValueError(INVALID)
    return rows, False


def _pdf(raw, page):
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(raw), strict=True)
        if reader.is_encrypted:
            return ["Protected PDF. Text preview unavailable."], False
        count = len(reader.pages)
        text = reader.pages[page].extract_text() or ""
    except Exception:
        return ["Could not read the PDF."], False
    rows, clipped = _excerpt(text[:65536], 0)
    lines = [f"PDF · Page {page + 1}/{count}", *(rows or ["No extractable text on this page."])]
    if clipped or len(text) > 65536:
        lines.append("Text truncated. See the original for the rest of this page.")
    return lines, page + 1 < count


def _document(raw, name, page):
    try:
        text = office.extract(raw, name).text
    except ValueError:
        return [office.UNAVAILABLE], False
    lines, more = _excerpt(text, page)
    return [f"Office preview · Excerpt {page + 1} · Numbers refer to extracted lines", *lines], more


def _image(raw):
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "WEBP", "GIF", "BMP", "TIFF")) as source:
            if source.width * source.height > 32_000_000:
                raise ValueError
            source.thumbnail((2048, 2048))
            pixels = ImageOps.exif_transpose(source).convert("RGB")
            pixels.info.clear()
            buffer = io.BytesIO()
            pixels.save(buffer, "JPEG", quality=90)
            return buffer.getvalue()
    except Exception:
        raise ValueError("This image cannot be previewed safely.") from None


def _id():
    return secrets.token_hex(12)


def _unique(name, used):
    parts = name.split("/")
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        stem, suffix = os.path.splitext(part) if last else (part, "")
        number = 1
        while True:
            candidate = "/".join(parts[: index + 1]).casefold()
            if candidate not in used or (not last and not used[candidate]):
                break
            number += 1
            parts[index] = f"{stem} ({number}){suffix}"
        used[candidate] = last
    return "/".join(parts)


class NoteWriter:
    """A single Desktop share can authorize only one note under its fixed nonce."""

    def __init__(self, owner: DesktopData, ttl: int):
        self._lock = owner._lock
        self._check_storage = owner._check_storage
        self._store = owner._store
        self._closed = False
        self._binding: tuple[str, str] | None = None
        self._committed = False
        self._nonce = generate_nonce()
        self._state = self._store.get_workspace_version(owner._wid)
        self._cap, self._grant = self._store.create_grant(
            owner._wid,
            protocol_version="0.5",
            label="Desktop note",
            modules=("core.write", "nbl.batch", "std.note"),
            scope=GrantScope(allowed_ops=frozenset({"note/add"}), allowed_note_ids=frozenset()),
            ttl_seconds=ttl,
        )

    @property
    def nonce(self) -> str:
        return self._nonce

    @property
    def state(self) -> int:
        return self._state

    @property
    def cap(self) -> str:
        return self._cap

    def _result(self, status, code, *, state=None, key=None, note=None):
        return dict(status=status, code=code, state=self.state if state is None else state, id=key, note=note)

    def _authorized(self, grant: GrantRecord | None):
        return (
            grant is not None
            and grant.id == self._grant.id
            and grant.workspace_id == self._grant.workspace_id
            and grant.modules == self._grant.modules
            and grant.scope == self._grant.scope
        )

    def _proof(self, code):
        # A writer cannot list or read notes. Privately check only the receipt's target
        # and never disclose a later owner edit under the original share.
        self._check_storage()
        with closing(self._store._connect()) as db:
            db.execute("BEGIN")
            grant = self._store._lookup_active_grant(
                db, self.cap, now_ts=self._store.clock(), protocol_version="0.5"
            )
            if not self._authorized(grant) or self._binding is None:
                return self._result(404, "NOT_FOUND")
            row = db.execute(
                "SELECT * FROM receipts WHERE workspace_id=? AND grant_id=? AND nonce=?",
                (grant.workspace_id, grant.id, self.nonce),
            ).fetchone()
            unknown = self._result(503, "UNVERIFIED")
            if row is None:
                return unknown
            rec = self._store._row_to_receipt(row)
            if (
                rec.program_sha256 != self._binding[0]
                or rec.result != "OK"
                or rec.code != "BATCH_EXECUTED"
                or rec.mode != "atomic"
                or rec.executed_state != self.state + 1
                or rec.total_count != 1
                or rec.ok_count != 1
                or len(rec.slots) != 1
            ):
                return unknown
            slot = rec.slots[0]
            if (
                slot.slot != 1
                or slot.status != "OK"
                or slot.op != "note/add"
                or slot.code != "NOTE_CREATED"
                or not re.fullmatch(r"note\.[1-9][0-9]{0,18}", slot.target)
            ):
                return unknown
            key = slot.target[5:]
            saved = db.execute(
                "SELECT content FROM notes WHERE workspace_id=? AND id=? AND deleted=0 AND revision=1",
                (grant.workspace_id, key),
            ).fetchone()
            if saved is None or sha256_bytes(saved["content"].encode()) != self._binding[1]:
                return unknown
            self._committed = True
            return self._result(200, code, state=rec.executed_state, key=key, note=saved["content"])

    def receipt(self, nonce: str) -> dict:
        with self._lock:
            if self._closed or nonce != self.nonce:
                return self._result(404, "NOT_FOUND")
            try:
                return self._proof("RECEIPT")
            except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError, RecursionError):
                return self._result(503, "UNVERIFIED")

    def execute(self, nonce: str, program: str) -> dict:
        with self._lock:
            if self._closed or nonce != self.nonce:
                return self._result(404, "NOT_FOUND")
            try:
                self._check_storage()
                grant = self._store.authenticate_cap(self.cap, protocol_version="0.5")
                if not self._authorized(grant):
                    return self._result(404, "NOT_FOUND")
                return self._execute(program)
            except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError, RecursionError):
                return self._result(503, "UNVERIFIED")

    def _execute(self, program):
        if not isinstance(program, str) or not program.isascii():
            return self._result(400, "INVALID_ENCODING")
        raw = program.encode("ascii")
        limits = Limits(max_batch_ops=1, max_text_bytes=MAX_MEMORY, max_program_bytes=MAX_MEMORY * 3 + 128)
        if len(raw) > limits.max_program_bytes:
            return self._result(414, "URI_TOO_LONG")
        # Desktop normalizes CRLF and CR to LF. Preserve the exact submitted bytes for
        # the PCP program digest, including escape casing and any explicit guard.
        prefix, slash, value = raw.rpartition(b"/")
        normalized = prefix + slash + re.sub(rb"%0[dD](?:%0[aA])?", b"%0A", value)
        result = compile_program(normalized, self._grant.allowed_registry(), limits)
        if result.diagnostic:
            return self._result(result.diagnostic.http_status, result.diagnostic.code)
        plan = result.plan
        if (
            len(plan.ops) != 1
            or plan.ops[0].op != "note/add"
            or plan.opts.lenient
            or plan.opts.view_receipt
            or plan.opts.claimed_by is not None
        ):
            return self._result(422, "INVALID_OPTION")
        text = plan.ops[0].args[0]
        if not text.strip() or self.cap in text:
            return self._result(422, "INVALID_TYPE")
        binding = (sha256_bytes(raw), sha256_bytes(text.encode()))
        if self._binding is not None and self._binding != binding:
            return self._result(
                409, "NONCE_REUSE", state=self._store.get_workspace_version(self._grant.workspace_id)
            )
        if self._committed:
            return self._proof("ALREADY_APPLIED")
        if plan.opts.expect_version not in (None, self.state):
            return self._result(
                409, "VERSION_CONFLICT", state=self._store.get_workspace_version(self._grant.workspace_id)
            )
        plan = replace(plan, opts=replace(plan.opts, expect_version=self.state))
        # Retain hashes across a lost response. An identical attempt uses the same
        # nonce, so the engine resolves any existing receipt before the guard.
        first = self._binding is None
        if not plan.opts.dry_run:
            self._binding = binding
        outcome = self._store.execute_batch(
            cap=self.cap, nonce=self.nonce, program_bytes=raw, plan=plan, protocol_version="0.5"
        )
        if outcome.result != "OK":
            if first or outcome.code == "VERSION_CONFLICT":
                self._binding = None
            return self._result(outcome.http_status, outcome.code, state=outcome.current_state)
        if plan.opts.dry_run:
            return self._result(200, "DRY_RUN", note=text)
        self._committed = True
        return self._proof("ALREADY_APPLIED" if outcome.code == "ALREADY_APPLIED" else "NOTE_CREATED")

    @_local
    def close(self):
        if not self._closed:
            self._closed = True
            self._store.revoke_grant(str(self._grant.id))


class DesktopData:
    def __init__(self, data_dir: Path, *, private_root: Path | None = None):
        self._lock = RLock()
        self._home = Path(data_dir).absolute()
        self._library = self._home / "uploads"
        self._private = self._home if private_root is None else Path(private_root).absolute()
        if not self._home.is_relative_to(self._private) or (private_root and ".." in self._home.parts):
            raise ValueError("The workspace must be inside the app data folder.")
        _prepare_library(self._library)
        self._home_identity = self._private.lstat()
        database = self._home / "desktop.db"
        _storage_identity(self._home, initializing=True)
        self._store = Storage(database)
        self._identity = _storage_identity(self._home)
        if os.name == "posix":
            self._library.chmod(0o700)
            database.chmod(0o600)
        ws = self._store.get_workspace_by_slug("desktop")
        if ws is None:
            ws = self._store.create_workspace(slug="desktop", name="Agent Memory")
        self._wid = ws.id
        with closing(self._store._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_uploads(
                       id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, original_name TEXT NOT NULL,
                       digest TEXT NOT NULL, stamp TEXT NOT NULL, UNIQUE(original_name, digest))""")
            # Local metadata is deliberately separate from the PCP note format.
            # Pre-existing notes need no rewrite. Each project has its own DB.
            db.executescript("""
                CREATE TABLE IF NOT EXISTS desktop_note_info(
                    workspace_id INTEGER NOT NULL, note_id INTEGER NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'note', pinned INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(workspace_id,note_id),
                    FOREIGN KEY(workspace_id,note_id) REFERENCES notes(workspace_id,id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS desktop_note_history(
                    workspace_id INTEGER NOT NULL, note_id INTEGER NOT NULL,
                    revision INTEGER NOT NULL, content TEXT NOT NULL, updated TEXT NOT NULL,
                    PRIMARY KEY(workspace_id,note_id,revision),
                    FOREIGN KEY(workspace_id,note_id) REFERENCES notes(workspace_id,id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS desktop_link_notes(
                    workspace_id INTEGER NOT NULL, note_id INTEGER NOT NULL,
                    PRIMARY KEY(workspace_id,note_id),
                    FOREIGN KEY(workspace_id,note_id) REFERENCES notes(workspace_id,id) ON DELETE CASCADE
                );
                CREATE TRIGGER IF NOT EXISTS desktop_link_note_delete AFTER UPDATE OF deleted ON notes
                WHEN NEW.deleted=1 BEGIN
                    DELETE FROM desktop_link_notes WHERE workspace_id=NEW.workspace_id AND note_id=NEW.id;
                END;
                CREATE TRIGGER IF NOT EXISTS desktop_note_delete AFTER UPDATE OF deleted ON notes
                WHEN NEW.deleted=1 BEGIN
                    DELETE FROM desktop_note_info
                    WHERE workspace_id=NEW.workspace_id AND note_id=NEW.id;
                    DELETE FROM desktop_note_history
                    WHERE workspace_id=NEW.workspace_id AND note_id=NEW.id;
                END;
            """)
        self._temporary = {}
        self._nodes = {}
        self._issued = set()

    def _check_storage(self):
        try:
            if _storage_identity(self._home) == self._identity:
                return
        except OSError:
            pass
        raise ValueError("The workspace data location changed. Reopen the workspace.")

    @_local
    def safety_notice(self, *, version=None) -> bool:
        """One local acceptance per installation profile, separate from all shared workspaces."""
        with closing(self._store._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_acceptance(
                        version TEXT PRIMARY KEY NOT NULL, accepted_at TEXT NOT NULL)""")
            if version is not None:
                if not isinstance(version, str) or not re.fullmatch(
                    r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}", version
                ):
                    raise ValueError("Invalid app version.")
                db.execute(
                    """INSERT INTO desktop_acceptance(version,accepted_at)
                       SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM desktop_acceptance)""",
                    (version, datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
            return db.execute("SELECT 1 FROM desktop_acceptance LIMIT 1").fetchone() is not None

    @_local
    def relay_terms(self, version: str, *, accept: bool = False) -> bool:
        """One record per accepted revision of the optional pcp.cx service terms."""
        with closing(self._store._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_relay_acceptance(
                        version TEXT PRIMARY KEY NOT NULL, accepted_at TEXT NOT NULL)""")
            if accept:
                db.execute(
                    "INSERT OR IGNORE INTO desktop_relay_acceptance(version, accepted_at) VALUES(?, ?)",
                    (version, datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
            return (
                db.execute("SELECT 1 FROM desktop_relay_acceptance WHERE version=?", (version,)).fetchone()
                is not None
            )

    @_local
    def open_note_writer(self, ttl: int) -> NoteWriter:
        if type(ttl) is not int or not 1 <= ttl <= 3600:
            raise ValueError("Choose a share duration between 1 second and 1 hour.")
        return NoteWriter(self, ttl)

    @_local
    def mark_link_note(self, key):
        """Local origin flag only. Never retain a link, session, or writer identity."""
        with closing(self._store._connect()) as db, db:
            db.execute(
                """INSERT OR IGNORE INTO desktop_link_notes
                   SELECT workspace_id,id FROM notes WHERE workspace_id=? AND id=? AND deleted=0""",
                (self._wid, self._number(key)),
            )

    @_local
    def memory_records(self, *, archived=False, only=None):
        """One consistent snapshot of the active or archived collection."""
        with closing(self._store._connect()) as db:
            rows = db.execute(
                """SELECT n.id,n.content,n.revision,n.updated_at,
                          EXISTS (SELECT 1 FROM desktop_link_notes l
                                  WHERE l.workspace_id=n.workspace_id AND l.note_id=n.id) AS via_link,
                          COALESCE(i.kind,'note') AS kind, COALESCE(i.pinned,0) AS pinned,
                          EXISTS (SELECT 1 FROM desktop_note_history h
                                  WHERE h.workspace_id=n.workspace_id AND h.note_id=n.id) AS history
                   FROM notes n LEFT JOIN desktop_note_info i
                   ON n.workspace_id=i.workspace_id AND n.id=i.note_id
                   WHERE n.workspace_id=? AND n.deleted=0 AND COALESCE(i.archived,0)=?
                   AND (? IS NULL OR n.id=?) ORDER BY n.id DESC""",
                (self._wid, int(archived), only, only),
            )
            return [
                dict(
                    id=str(row["id"]),
                    text=row["content"],
                    revision=row["revision"],
                    kind=row["kind"],
                    pinned=bool(row["pinned"]),
                    updated=row["updated_at"],
                    via_link=bool(row["via_link"]),
                    history=bool(row["history"]),
                )
                for row in rows
            ]

    def memories(self):
        return [dict(id=row["id"], text=row["text"]) for row in self.memory_records()]

    @staticmethod
    def _metadata(kind, pinned):
        if kind not in KINDS or type(pinned) is not bool:
            raise ValueError("Choose a memory type and pin state.")

    def _annotate(self, db, number, kind, pinned, archived):
        self._metadata(kind, pinned)
        if type(archived) is not bool:
            raise ValueError(INVALID)
        db.execute(
            """INSERT INTO desktop_note_info(workspace_id,note_id,kind,pinned,archived)
               VALUES(?,?,?,?,?) ON CONFLICT(workspace_id,note_id) DO UPDATE SET
               kind=excluded.kind, pinned=excluded.pinned, archived=excluded.archived""",
            (self._wid, number, kind, int(pinned and not archived), int(archived)),
        )

    @_local
    def organize_memory(self, key, *, kind, pinned, archived, revision):
        number = self._number(key)
        with closing(self._store._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if (
                type(revision) is not int
                or not db.execute(
                    "SELECT 1 FROM notes WHERE workspace_id=? AND id=? AND deleted=0 AND revision=?",
                    (self._wid, number, revision),
                ).fetchone()
            ):
                raise ValueError("This memory changed. Reopen it first.")
            self._annotate(db, number, kind, pinned, archived)

    @_local
    def memory_history(self, key):
        with closing(self._store._connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT h.revision,h.content AS text,h.updated FROM desktop_note_history h
                JOIN notes n ON n.workspace_id=h.workspace_id AND n.id=h.note_id
                WHERE h.workspace_id=? AND h.note_id=? AND n.deleted=0 ORDER BY h.revision DESC LIMIT ?""",
                    (self._wid, self._number(key), HISTORY),
                )
            ]

    @_local
    def restore_memory(self, key, version, revision):
        if type(version) is not int or type(revision) is not int:
            raise ValueError(INVALID)
        old = next((v for v in self.memory_history(key) if v["revision"] == version), None)
        if not old:
            raise ValueError("This version is no longer available.")
        self.update_memory(key, old["text"], revision=revision)

    @contextmanager
    def _writer(self, *ops):
        cap, grant = self._store.create_grant(
            self._wid,
            protocol_version="0.5",
            label="Desktop",
            modules=("core.write", "nbl.batch", "std.note", "std.ticket"),
            scope=GrantScope(allowed_ops=frozenset(ops)),
            ttl_seconds=60,
        )

        def execute(command):
            program = command.encode("ascii")
            result = compile_program(
                program,
                grant.allowed_registry(),
                Limits(max_text_bytes=MAX_MEMORY, max_program_bytes=MAX_MEMORY * 3 + 128),
            )
            if not result.plan:
                raise ValueError("Invalid input for Agent Memory.")
            nonce = generate_nonce()
            try:
                outcome = self._store.execute_batch(
                    cap=cap, nonce=nonce, program_bytes=program, plan=result.plan, protocol_version="0.5"
                )
            except (OSError, sqlite3.Error):
                # The transaction may have committed. Try its durable receipt
                # under the original local grant. Never run the operation again.
                outcome = None
            if outcome is not None and outcome.result != "OK":
                raise ValueError("Agent Memory rejected the change. Reload your notes.")
            receipt = None
            for _ in range(2):
                try:
                    check = self._store.read_receipt(cap, nonce, protocol_version="0.5")
                    receipt = check[2] if check else None
                    if receipt:
                        break
                except (OSError, sqlite3.Error):
                    continue
            if (
                not receipt
                or receipt.workspace_id != self._wid
                or receipt.grant_id != grant.id
                or receipt.nonce != nonce
                or receipt.program_sha256 != sha256_bytes(program)
                or receipt.result != "OK"
                or receipt.code != "BATCH_EXECUTED"
                or receipt.mode != "atomic"
                or receipt.total_count != 1
                or receipt.ok_count != 1
                or len(receipt.slots) != 1
                or receipt.slots[0].status != "OK"
                or receipt.slots[0].op != result.plan.ops[0].op
            ):
                raise UnverifiedChange("Could not verify the change. Check Agent Memory before retrying.")
            return receipt.slots[0].target

        try:
            yield execute
        finally:
            self._store.revoke_grant(str(grant.id))

    @staticmethod
    def _text(text):
        if not isinstance(text, str):
            raise ValueError(INVALID)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if (
            not text.strip()
            or len(text.encode()) > MAX_MEMORY
            or text in (".", "..", "--")
            or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text)
        ):
            raise ValueError("Enter a note of up to 16 KiB of UTF-8 text.")
        return text

    @staticmethod
    def _number(key):
        if not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]{0,17}", key):
            raise ValueError(INVALID)
        return int(key)

    @_local
    def add_memory(self, text, *, kind="note", pinned=False):
        self._metadata(kind, pinned)
        value = self._text(text)
        with self._writer("note/add") as execute:
            note = execute("note/add/" + quote(value, safe=""))
        key = note.removeprefix("note.")
        if kind != "note" or pinned:
            try:
                self.organize_memory(key, kind=kind, pinned=pinned, archived=False, revision=1)
            except ValueError:
                raise UnverifiedChange(
                    "Note saved, but its label could not be verified. Reload before editing."
                ) from None
        return key

    @_local
    def verify_memory(self, key, text):
        with closing(self._store._connect()) as db:
            row = db.execute(
                "SELECT content FROM notes WHERE workspace_id=? AND id=? AND deleted=0",
                (self._wid, self._number(key)),
            ).fetchone()
        return row is not None and row["content"] == text

    @_local
    def update_memory(self, key, text, *, expected=None, revision=None, kind=None, pinned=None):
        # PCP notes have no public update operation. This edit is local to the private desktop database.
        value = self._text(text)
        number = self._number(key)
        with closing(self._store._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT content, revision, updated_at FROM notes WHERE workspace_id=? AND id=? AND deleted=0
                   AND NOT EXISTS (SELECT 1 FROM desktop_note_info WHERE workspace_id=? AND note_id=? AND archived=1)""",
                (self._wid, number, self._wid, number),
            ).fetchone()
            if (
                not row
                or (expected is not None and row["content"] != expected)
                or (revision is not None and (type(revision) is not int or row["revision"] != revision))
            ):
                raise ValueError("This memory changed. Reopen it first.")
            if kind is not None or pinned is not None:
                self._annotate(db, number, kind, pinned, False)
            if row["content"] == value:
                return
            db.execute(
                "INSERT INTO desktop_note_history(workspace_id,note_id,revision,content,updated) VALUES(?,?,?,?,?)",
                (self._wid, number, row["revision"], row["content"], row["updated_at"]),
            )
            db.execute(
                "DELETE FROM desktop_note_history WHERE workspace_id=? AND note_id=? AND revision<=?",
                (self._wid, number, row["revision"] - HISTORY),
            )
            db.execute(
                """UPDATE notes SET content=?,revision=revision+1,updated_at=?
                    WHERE workspace_id=? AND id=? AND deleted=0""",
                (value, epoch_to_iso(self._store.clock()), self._wid, number),
            )
            db.execute("UPDATE workspaces SET version=version+1 WHERE id=?", (self._wid,))

    @_local
    def remove_memory(self, key):
        number = self._number(key)
        with self._writer("note/stage_delete", "ticket/confirm") as execute:
            ticket = execute(f"note/stage_delete/{number}")
            execute("ticket/confirm/" + ticket)

    def _stored(self):
        with closing(self._store._connect()) as db:
            return {
                r["id"]: _File(
                    r["id"], r["name"], self._library / r["id"], tuple(json.loads(r["stamp"])), True
                )
                for r in db.execute("SELECT id,name,stamp FROM desktop_uploads ORDER BY rowid")
            }

    def _used_names(self):
        used = {}
        for item in (*self._temporary.values(), *self._stored().values()):
            _unique(item.name, used)
        return used

    @_local
    def uploads(self):
        return [item.info() for item in self._stored().values()]

    def _sources(self, paths, *, roots=None, reserved=()):
        seen = set()
        # Two picked folders can have the same leaf name. Preserve separate
        # trees without disclosing either parent directory.
        roots = {} if roots is None else dict(roots)
        used = set(reserved)

        def walk(path, name):
            if path in seen or self._private == path or self._private in path.parents:
                return
            seen.add(path)
            stamp = path.lstat()
            # macOS can expose different spellings of the same directory.
            if _unsafe(path, stamp) or os.path.samestat(stamp, self._home_identity):
                return
            if stat.S_ISREG(stamp.st_mode):
                yield _File(_id(), name, path, _stamp(stamp))
            elif stat.S_ISDIR(stamp.st_mode):
                with _opened(path, _stamp(stamp), directory=True) as folder:
                    with os.scandir(folder) as listing:
                        children = sorted(entry.name for entry in listing if not entry.name.startswith("."))
                for child in children:
                    yield from walk(path / child, name + "/" + child)

        if not isinstance(paths, list) or not paths:
            raise ValueError("Select files or a folder.")
        found = False
        for raw in paths:
            if not isinstance(raw, str) or "\x00" in raw:
                raise ValueError(INVALID)
            path = Path(raw)
            if (
                not path.is_absolute()
                or not path.name
                or ".." in path.parts
                or path.anchor.startswith("\\\\")
            ):
                raise ValueError(INVALID)
            _checked(path, excluded=self._home_identity)
            name = path.name
            if stat.S_ISDIR(path.lstat().st_mode):
                if path not in roots:
                    suffix = 1
                    while name.casefold() in used:
                        suffix += 1
                        name = f"{path.name} ({suffix})"
                    roots[path] = name
                    used.add(name.casefold())
                name = roots[path]
            for item in walk(path, name):
                found = True
                yield item
        if not found:
            raise ValueError("This selection contains no eligible files.")

    @_local
    def import_uploads(self, paths):
        used = self._used_names()
        result = []
        created = []
        try:
            with closing(self._store._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                for source in self._sources(paths):
                    target = self._library / source.key
                    digest = hashlib.sha256()
                    _checked(self._library, managed=True)
                    with source.open() as stream, target.open("xb") as dest:
                        created.append(target)
                        while chunk := stream.read(1024 * 1024):
                            digest.update(chunk)
                            dest.write(chunk)
                    fingerprint = digest.hexdigest()
                    if db.execute(
                        "SELECT id FROM desktop_uploads WHERE original_name=? AND digest=?",
                        (source.name, fingerprint),
                    ).fetchone():
                        target.unlink()
                        continue
                    item = _File(source.key, _unique(source.name, used), target, _stamp(target.lstat()), True)
                    db.execute(
                        "INSERT INTO desktop_uploads VALUES (?,?,?,?,?)",
                        (item.key, item.name, source.name, fingerprint, json.dumps(item.stamp)),
                    )
                    result.append(item.info())
        except BaseException:
            for path in created:
                path.unlink(missing_ok=True)
            raise
        return result

    @_local
    def remove_upload(self, key):
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{24}", key):
            raise ValueError(INVALID)
        with closing(self._store._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("DELETE FROM desktop_uploads WHERE id=?", (key,)).rowcount != 1:
                raise ValueError(INVALID)
            _checked(self._library, managed=True)
            (self._library / key).unlink(missing_ok=True)
        self._invalidate({key})

    @_local
    def select_files(self, paths, *, include_existing=False):
        existing = {}
        roots = {}
        for item in self._temporary.values():
            depth = item.name.count("/")
            if depth:
                roots[item.path.parents[depth - 1]] = item.name.split("/", 1)[0]
            existing[item.path, item.stamp, depth] = item
        used = self._used_names()
        added = {}
        picked = []
        for source in self._sources(paths, roots=roots, reserved=used):
            # A file picked directly must not inherit the path of a previously
            # selected parent. Re-selecting a staged item should still pick it.
            item = existing.get((source.path, source.stamp, source.name.count("/")))
            if item is None:
                item = _File(source.key, _unique(source.name, used), source.path, source.stamp)
                added[item.key] = item
            elif not include_existing:
                continue
            picked.append(item.info())
        self._temporary.update(added)
        return picked

    def _invalidate(self, removed):
        if any(node.item and node.item.key in removed for node in self._nodes.values()):
            self._nodes.clear()
            self._issued.clear()

    @_local
    def forget_files(self, ids):
        for key in ids:
            self._temporary.pop(key, None)
        self._invalidate(set(ids))

    @_local
    def entries(self, ids):
        """Replace the entire grant. Only links issued in this selection can be followed."""
        self._nodes.clear()
        self._issued.clear()
        if not isinstance(ids, list) or not all(isinstance(k, str) for k in ids):
            raise ValueError(INVALID)
        if not ids:
            return []
        pool = self._stored() | self._temporary
        root = _id()
        nodes = {root: _Node()}
        for key in dict.fromkeys(ids):
            if key not in pool:
                raise ValueError(INVALID)
            item = pool[key]
            with item.open():
                pass
            current = root
            for part in item.name.split("/"):
                parent = nodes[current]
                if parent.item or part in ("", ".", ".."):
                    raise ValueError(INVALID)
                if part not in parent.children:
                    if len(nodes) >= MAX_NODES:
                        raise ValueError("Too many files and folders for one share.")
                    child = _id()
                    parent.children[part] = child
                    path = parent.name + "/" + part if parent.name else part
                    nodes[child] = _Node(path, current)
                current = parent.children[part]
            if nodes[current].children or nodes[current].item:
                raise ValueError("Two files have the same name. Change your selection.")
            nodes[current].item = item
        self._nodes = nodes
        return self._directory(root, 0)["links"]

    @_local
    def selected_target(self, node):
        if node not in self._issued:
            return None
        item = self._nodes[node.partition("_")[0]].item
        if item and not item.managed and item.stamp[2] <= MAX_TEXT and _kind(item.name) in ("text", "file"):
            return item
        return None

    @_local
    def edit_selected(self, item, text, *, append):
        from pcp.desktop_fs import replace_selected

        if item.managed or self._temporary.get(item.key) != item:
            raise ValueError(INVALID)
        if append:
            with item.open() as stream:
                text = stream.read(MAX_TEXT + 1).decode("utf-8") + text
        stamp = replace_selected(item.path, item.stamp, text.encode(), private=self._private)
        edited = replace(item, stamp=stamp)
        self._temporary[item.key] = edited
        for node in self._nodes.values():
            if node.item == item:
                node.item = edited
        return edited

    def _page(self, lines, links):
        new = {link["node"] for link in links}
        if len(new | self._issued) >= MAX_NODES:
            raise ValueError("This share has reached its link limit.")
        self._issued.update(new)
        return dict(lines=lines, links=links)

    @staticmethod
    def _navigation(key, node, page, more):
        links = []
        if page:
            links.append(dict(label="PREV", node=f"{key}_{page - 1}" if page > 1 else key))
        if more:
            links.append(dict(label="NEXT", node=f"{key}_{page + 1}"))
        if node.parent != "root":
            links.append(dict(label="UP", node=node.parent))
        return links

    def _directory(self, key, page):
        node = self._nodes[key]
        order = sorted(
            node.children.items(), key=lambda p: (self._nodes[p[1]].item is not None, p[0].casefold())
        )
        start = page * PAGE_SIZE
        rows = order[start : start + PAGE_SIZE]
        lines = [f"Folder /{node.name}", f"Entries {start + 1}–{start + len(rows)} of {len(order)}"]
        links = []
        for name, child in rows:
            file = self._nodes[child].item
            label = f"FILE {name} · {file.stamp[2]} B" if file else f"DIR {name}/"
            links.append(dict(label=label.encode()[:512].decode("utf-8", "ignore"), node=child))
        links += self._navigation(key, node, page, start + len(rows) < len(order))
        return self._page(lines, links)

    def _document(self, key, part):
        node = self._nodes[key]
        file = node.item
        kind = _kind(file.name)
        size = file.stamp[2]
        with file.open() as stream:
            if part in ("raw", "image"):
                if size > MAX_RAW:
                    raise ValueError("Downloads are limited to 12 MiB.")
                raw = stream.read(MAX_RAW + 1)
                name = file.name.split("/")[-1]
                mime = "application/octet-stream"
                if part == "image":
                    raw, name, mime = _image(raw), "preview.jpg", "image/jpeg"
                elif kind == "pdf" and raw.startswith(b"%PDF-"):
                    mime = "application/pdf"
                if len(raw) > MAX_RAW:
                    raise ValueError("File too large.")
                return dict(
                    mime=mime,
                    name=name.encode()[:255].decode("utf-8", "ignore"),
                    data=base64.b64encode(raw).decode("ascii"),
                )

            page = int(part or 0)
            version = hashlib.sha256(str(file.stamp).encode()).hexdigest()[:16]
            lines = [f"File /{node.name}", f"ID {key} · Version {version} · {size} B"]
            if file.managed:
                lines.append("Fixed upload · This copy stays unchanged when the original changes.")
            links = []
            more = False
            if kind == "text":
                try:
                    clipped = size > MAX_TEXT
                    text = codecs.getincrementaldecoder("utf-8-sig")().decode(
                        stream.read(MAX_TEXT), final=not clipped
                    )
                    if "\x00" in text:
                        raise ValueError
                    rows, more = _excerpt(text, page)
                    if clipped:
                        lines.append("Text preview limited to the first MiB.")
                    lines.append(f"Excerpt {page + 1} · Line numbers from the beginning of the file")
                    lines.extend(rows or ["Empty file."])
                except ValueError:
                    lines.append("This file is not valid UTF-8 text.")
            elif kind == "pdf" and size <= MAX_RAW:
                rows, more = _pdf(stream.read(MAX_RAW), page)
                lines.extend(rows)
            elif kind == "office" and size <= MAX_RAW:
                rows, more = _document(stream.read(MAX_RAW), file.name, page)
                lines.extend(rows)
            elif kind == "image" and size <= MAX_RAW:
                links.append(dict(label="IMAGE · Preview without metadata", node=f"{key}_image"))
                lines.append("Originals may include location and other metadata.")
            if size <= MAX_RAW:
                links.append(dict(label="DOWNLOAD · Original file", node=f"{key}_raw"))
            else:
                lines.append("File exceeds 12 MiB. Download and media preview unavailable.")
            links.extend(self._navigation(key, node, page, more))
            return self._page(lines, links)

    @_local
    def view(self, node):
        if not isinstance(node, str) or node == "root" or node not in self._issued:
            raise ValueError(INVALID)
        key, _, part = node.partition("_")
        if self._nodes[key].item:
            return self._document(key, part)
        return self._directory(key, int(part or 0))
