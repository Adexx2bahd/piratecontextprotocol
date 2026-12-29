"""Desktop session writer. Only locally selected or observed objects are addressable."""

from __future__ import annotations

import hashlib
import threading
from collections import deque
from time import strftime

from pcp.desktop_data import KINDS, MAX_MEMORY, MAX_TEXT, UnverifiedChange
from pcp.identifiers import generate_cap, generate_nonce, is_valid_nonce
from pcp.nbl import Limits, PlanOptions, compile_program
from pcp.nbl.schema import registry_from_manifest

REGISTRY = registry_from_manifest(
    [
        {"name": name, "effect": "WRITE", "parameters": dict.fromkeys(fields.split(), "TEXT")}
        for name, fields in [
            ("note/add", "text"),
            ("note/remember", "kind text"),
            ("note/update", "target text"),
            ("note/append", "target text"),
            ("files/create", "target name text"),
            ("files/mkdir", "target name"),
            ("files/replace", "target text"),
            ("files/append", "target text"),
            ("files/clear", "target"),
        ]
    ],
    "desktop",
)


class SessionWriter:
    """One local grant, separate from the reader. A nonce names one exact intent."""

    def __init__(self, data, memories, computer, live, *, collaborate=False, memory_info=None):
        if type(collaborate) is not bool:
            raise ValueError("Invalid collaboration permission.")
        self.cap = generate_cap()
        self.nonce = generate_nonce()
        self.state = 0
        self.saved = None
        self.data = data
        self.memories = memories
        # A writer may follow up on records it added. Only collaboration
        # publishes new records to holders of the independent reader link.
        self.editor_notes = memories if collaborate else dict(memories)
        self._revisions = {k: v.get("revision") for k, v in (memory_info or {}).items() if k in memories}
        self.collaborate = collaborate
        self.computer = computer
        self.live = live
        self._closed = False
        self._lock = threading.RLock()
        self._targets = {}
        self._keys = {}
        self._receipts = {}
        self.activity = computer.activity if computer else deque(maxlen=12)

    def close(self):
        with self._lock:
            self._closed = True
            self._targets.clear()
            self._keys.clear()
            self._receipts.clear()

    def _bind(self, kind, value):
        target = kind, value
        if target not in self._keys:
            key = generate_cap()
            self._keys[target] = key
            self._targets[key] = target
        return self._keys[target]

    def target(self, node):
        with self._lock:
            if self._closed or not self.live():
                return None
            if self.computer:
                entry = self.computer.write_target(node)
                if entry is not None:
                    kind = "folder" if entry.directory else "file"
                    return [kind, self._bind(kind, entry)]
            elif node.startswith("mem_") and node[4:] in self.editor_notes:
                key = node[4:]
                return ["note", self._bind("note", (key, self.editor_notes[key], self._revisions.get(key)))]
            else:
                item = self.data.selected_target(node)
                if item:
                    return ["file", self._bind("selected", item)]
            return None

    def _result(self, status, code, *, key=None, note=None, target=None):
        return dict(status=status, code=code, state=self.state, id=key, note=note, target=target)

    def receipt(self, nonce):
        return self.execute(nonce, None)

    def execute(self, nonce, program):
        with self._lock:
            if self._closed or not self.live() or not isinstance(nonce, str) or not is_valid_nonce(nonce):
                return self._result(404, "NOT_FOUND")
            prior = self._receipts.get(nonce)
            if program is not None and (not isinstance(program, str) or not program.isascii()):
                return self._result(400, "INVALID_ENCODING")
            raw = program.encode("ascii") if program is not None else None
            digest = hashlib.sha256(raw).digest() if raw is not None else None
            if prior:
                original, result = prior
                if raw is not None and original != digest:
                    return self._result(409, "NONCE_REUSE")
                if result["status"] == 200:
                    return dict(result, code="RECEIPT" if program is None else "ALREADY_APPLIED")
                return result
            if raw is None:
                return self._result(404, "NOT_FOUND")
            plan = compile_program(
                raw,
                REGISTRY,
                Limits(max_batch_ops=1, max_text_bytes=MAX_MEMORY, max_program_bytes=MAX_MEMORY * 3 + 128),
            ).plan
            if not plan or len(plan.ops) != 1 or plan.opts != PlanOptions():
                return self._result(422, "INVALID_PROGRAM")
            command = plan.ops[0]
            if any(self.cap in value for value in command.args):
                return self._result(422, "INVALID_TEXT")
            # An ambiguous result must never trigger a second mutation. All state, including
            # this ledger, is discarded on disconnect and the old link becomes unusable.
            self._receipts[nonce] = (digest, self._result(503, "UNVERIFIED"))
            applied = False
            try:
                code, key, note, target = self._apply(command)
                applied = True
                if note is not None and not self.data.verify_memory(key, note):
                    return self._receipts[nonce][1]
                evidence = self._evidence(command.op, target, note)
            except UnverifiedChange:
                return self._receipts[nonce][1]
            except (ValueError, KeyError):
                result = (
                    self._result(503, "UNVERIFIED") if applied else self._result(409, "TARGET_UNAVAILABLE")
                )
            except OSError:
                result = self._result(503, "UNVERIFIED")
            else:
                self.state += 1
                self.nonce = generate_nonce()
                self.activity.appendleft(strftime("%H:%M:%S") + " · " + code.replace("_", " ").capitalize())
                if note is not None:
                    # The reader holds this exact selection. Publish verified writes
                    # in place without ever loading unrelated workspace notes.
                    if key in self.memories or (self.collaborate and code == "NOTE_CREATED"):
                        self.memories[key] = note
                    if not self.computer:
                        self.editor_notes[key] = note
                    self.saved = {"id": key, "note": note}
                result = self._result(200, code, key=key, note=note, target=target)
                result["evidence"] = evidence
            self._receipts[nonce] = (digest, result)
            return result

    def _evidence(self, op, target, note):
        """Bind file proof to the bytes just read back, including previous content on append."""
        kind, item = self._targets[target]
        if kind == "folder":
            self.computer.fs.check(item)
            return {"operation": op}
        if kind == "note":
            data = note.encode("utf-8")
        elif kind == "selected":
            with item.open() as stream:
                data = stream.read(MAX_TEXT + 1)
        else:
            data = self.computer.fs.read(item, limit=MAX_TEXT)
        if len(data) > MAX_TEXT:
            raise ValueError
        return {"operation": op, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def _apply(self, command):
        op = command.op
        args = command.args
        if op in ("note/add", "note/remember"):
            text = self.data._text(args[-1])
            if op == "note/remember":
                if args[0] not in KINDS:
                    raise ValueError
                key = self.data.add_memory(text, kind=args[0])
            else:
                key = self.data.add_memory(text)
            self._revisions[key] = 1
            return "NOTE_CREATED", key, text, self._bind("note", (key, text, 1))

        kind, item = self._targets[args[0]]
        if op in ("note/update", "note/append") and kind == "note":
            key, old, revision = item
            text = self.data._text((old if op == "note/append" else "") + args[1])
            self.data.update_memory(key, text, expected=old, revision=revision)
            self._forget(kind, item)
            if revision is not None:
                revision += int(old != text)
            self._revisions[key] = revision
            return "NOTE_UPDATED", key, text, self._bind("note", (key, text, revision))
        if kind == "folder" and op in ("files/create", "files/mkdir"):
            if op == "files/mkdir":
                new = self.computer.fs.mkdir(item, args[1])
                return "FOLDER_CREATED", None, None, self._bind("folder", new)
            new = self.computer.fs.write(item, args[2], name=args[1])
            return "FILE_CREATED", None, None, self._bind("file", new)
        if kind not in ("file", "selected") or op not in ("files/replace", "files/append", "files/clear"):
            raise ValueError
        text = "" if op == "files/clear" else args[1]
        if kind == "selected":
            new = self.data.edit_selected(item, text, append=op == "files/append")
        else:
            if op == "files/append":
                text = self.computer.fs.read(item, limit=MAX_TEXT).decode("utf-8") + text
            if not self.live():
                raise ValueError
            new = self.computer.fs.write(item, text)
        self._forget(kind, item)
        return "FILE_UPDATED", None, None, self._bind(kind, new)

    def _forget(self, kind, value):
        self._targets.pop(self._keys.pop((kind, value)))
