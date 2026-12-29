"""Separate live file and diagnostic views with session-local navigation handles."""

from __future__ import annotations

import base64
import hashlib
import time
import unicodedata
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from threading import RLock

from pcp import desktop_documents as office
from pcp.desktop_data import MAX_RAW, MAX_TEXT, _document, _excerpt, _fragments, _image, _kind, _pdf
from pcp.desktop_fs import SafeFS
from pcp.desktop_query import MAX_BYTES, Query, choices
from pcp.desktop_terminal import Terminal, View
from pcp.identifiers import generate_nonce, generate_seed
from pcp.nbl import Limits, PlanOptions, compile_program
from pcp.nbl.schema import registry_from_manifest

PAGE = 36
MAX_CHILDREN = 4096
MAX_HANDLES = 9800
RESULTS = 20
SEARCH = registry_from_manifest(
    [
        {"name": "files/" + op, "effect": "READ", "parameters": {"term": "TEXT"}}
        for op in ("search", "content", "find")
    ],
    "computer",
)


def _fold(value):
    return unicodedata.normalize("NFC", value).casefold()


def _location(item):
    if item is None:
        return "Computer"
    return item.root.rstrip("/") + "/" + "/".join(item.parts)


def _text(raw):
    text = raw.decode("utf-8-sig")
    if "\0" in text:
        raise ValueError
    return text


def _label(value):
    if len(value.encode()) <= 510:
        return value
    return (
        value.encode()[:190].decode(errors="ignore") + " … " + value.encode()[-300:].decode(errors="ignore")
    )


@dataclass
class _Scan:
    """Bound each GET. Reopening an earlier result never consumes the next page."""

    folders: deque
    pending: deque = field(default_factory=deque)
    pages: list = field(default_factory=list)
    examined: int = 0
    skipped: int = 0

    def advance(self, fs, scope, query, content, live):
        deadline = time.monotonic() + 1.0
        remaining = 8 * MAX_TEXT
        needle = _fold(query.text)
        hits = []
        for _ in range(2500):
            if not live():
                raise ValueError
            if len(hits) >= RESULTS or remaining <= 0 or time.monotonic() >= deadline:
                break
            if not self.pending:
                if not self.folders:
                    break
                folder = self.folders.popleft()
                try:
                    children, more = fs.children(folder, limit=MAX_CHILDREN)
                    self.pending.extend(children)
                    self.skipped += int(more)
                except (ValueError, OSError):
                    self.skipped += 1
                continue
            entry = self.pending.popleft()
            self.examined += 1
            if entry.directory:
                # A nested root such as Home is already searched separately at computer scope.
                duplicate = scope is None and fs.roots[entry.root].joinpath(*entry.parts) in fs.roots.values()
                if not duplicate:
                    if len(self.folders) < 8192 and len(entry.parts) < 64:
                        self.folders.append(entry)
                    else:
                        self.skipped += 1
            if content != "text" and needle in _fold(entry.name):
                hits.append((entry, None, 0))
            elif content != "names" and not entry.directory and _kind(entry.name) in ("text", "office"):
                document = _kind(entry.name) == "office"
                limit = MAX_RAW if document else MAX_TEXT
                if entry.size > limit:
                    self.skipped += 1
                    continue
                remaining -= entry.size
                try:
                    raw = fs.read(entry, limit=limit)
                    text = office.extract(raw, entry.name).text if document else _text(raw)
                    if document:
                        remaining -= len(text.encode())
                except (ValueError, OSError):
                    self.skipped += 1
                    continue
                for number, line in enumerate(text.splitlines(), 1):
                    pos = _fold(line).find(needle)
                    if pos >= 0:
                        section = 0
                        for section, row, offset, part in _fragments(text):
                            if row == number and pos < offset + len(part):
                                break
                        hits.append((entry, number, section))
                        break
        more = bool(self.pending or self.folders)
        self.pages.append((hits, self.examined, self.skipped, more))


class _Navigation:
    """Each grant issues its own opaque handles, starting with a single root."""

    def __init__(self, *root):
        self.direct = False
        self._navigation = RLock()
        self.activity = deque(maxlen=12)
        self._nodes = {"root": root}
        self._handles = {root: "root"}

    def _record(self, description):
        self.activity.appendleft(time.strftime("%H:%M:%S") + " · " + _label(description))

    def _link(self, label, *route):
        # Listing two directories may overlap. Only protect publication of
        # opaque handles, never hold this lock across filesystem operations.
        with self._navigation:
            if route not in self._handles:
                if len(self._nodes) >= MAX_HANDLES:
                    raise ValueError("This session reached its link limit.")
                handle = generate_seed()
                if handle in self._nodes:
                    raise ValueError
                self._nodes[handle] = route
                self._handles[route] = handle
            return {"label": _label(label), "node": self._handles[route]}


class Diagnostics(_Navigation):
    """Read-only diagnostic links. Drive checks are limited to storage statistics."""

    def __init__(self, fs: SafeFS):
        super().__init__(View())
        self._terminal = Terminal(fs)

    def write_target(self, node):
        return None

    def view(self, node, live, search=None):
        if not live() or search is not None or node not in self._nodes:
            raise ValueError
        (view,) = self._nodes[node]
        self._record("Diagnostics · " + view.section)
        lines, options = self._terminal.view(view, live)
        return {"lines": lines, "links": [self._link(label, route) for label, route in options]}


class Computer(_Navigation):
    """Browse and search the file locations reviewed for this grant."""

    def __init__(self, fs: SafeFS):
        super().__init__("folder", None)
        self.fs = fs
        self._scopes = {}
        self._nonces = {}
        self._scans = OrderedDict()

    def _offer(self, entry, prefix=""):
        kind = "DIR " if entry.directory else "FILE "
        return self._link(prefix or (kind + entry.name), "folder" if entry.directory else "file", entry)

    def _up(self, item):
        parent = self.fs.parent(item)
        return self._link("UP · " + _location(parent), "folder", parent)

    def _instructions(self, scope):
        if not self.direct:
            return []
        with self._navigation:
            if scope not in self._nonces:
                nonce = generate_nonce()
                if nonce in self._scopes:
                    raise ValueError
                self._nonces[scope] = nonce
                self._scopes[nonce] = scope
            nonce = self._nonces[scope]
        return [
            "Optional search GET in this location. B is the original entry (ROOT). Encode the term once as one UTF-8 segment.",
            f"Both: B/n/{nonce}/b/files/find/{{text}}",
            f"Names: B/n/{nonce}/b/files/search/{{text}}",
            f"Text: B/n/{nonce}/b/files/content/{{text}}",
        ]

    def _folder(self, scope, page=0, expected=None):
        lines = [
            "LIVE · " + _location(scope),
            "SEARCH is a link. For search requests, enter a term with LETTER or DIGIT links and choose SEARCH BOTH for names and text.",
            "For a number select one DIGIT per digit. Follow NEXT in the results even on empty pages.",
        ]
        links = [self._link("SEARCH · names or text in this location", "query", scope, Query())]
        lines.extend(self._instructions(scope))
        if scope is None:
            lines.append("Only locations available to PCP. Some files and folders are excluded.")
            for name in self.fs.roots:
                try:
                    links.append(self._offer(self.fs.root(name)))
                except (ValueError, OSError):
                    lines.append("Location unavailable.")
        else:
            try:
                children, truncated = self.fs.children(scope, limit=MAX_CHILDREN)
            except (OSError, ValueError):
                self._record("Unavailable · " + _location(scope))
                raise
            version = hashlib.sha256()
            for item in children:
                version.update(item.name.encode() + b"\0" + item.version.encode() + b"\0")
            stamp = version.hexdigest()[:16]
            if expected and stamp != expected:
                self._record("Changed · " + _location(scope))
                return ["Directory changed. Reopen it from the first page."], [self._offer(scope)]
            start = page * PAGE
            lines.append(
                f"STATE {stamp} · Showing {min(len(children), start + 1)}–{min(start + PAGE, len(children))} of {len(children)} visible entries."
            )
            if truncated:
                lines.append("PARTIAL · Directory limit reached. Some entries are omitted.")
            if not children:
                lines.append("No visible entries. Excluded items are not listed.")
            links.extend(self._offer(entry) for entry in children[start : start + PAGE])
            if start + PAGE < len(children):
                links.append(self._link("NEXT", "folder", scope, page + 1, stamp))
            if page:
                links.append(self._link("PREV", "folder", scope, page - 1, stamp))
            links.append(self._up(scope))
        self._record("Browse " + _location(scope))
        return lines, links

    def _file(self, entry, page=0):
        self.fs.check(entry)
        self._record("Read " + _location(entry))
        lines = ["FILE · " + _location(entry), f"STATE {entry.version} · {entry.size} bytes"]
        links = []
        kind = _kind(entry.name)
        if kind == "image" and entry.size <= MAX_RAW:
            links.append(self._link("IMAGE · preview", "image", entry))
        elif kind == "pdf" and entry.size <= MAX_RAW:
            rows, more = _pdf(self.fs.read(entry, limit=MAX_RAW), page)
            lines.extend(rows)
            self._pages(links, entry, page, more)
        elif kind == "office" and entry.size <= MAX_RAW:
            rows, more = _document(self.fs.read(entry, limit=MAX_RAW), entry.name, page)
            lines.extend(rows)
            self._pages(links, entry, page, more)
        elif entry.size <= MAX_TEXT and kind in ("text", "file"):
            raw = self.fs.read(entry, limit=MAX_TEXT)
            try:
                text = _text(raw)
            except ValueError:
                lines.append("No UTF-8 preview for this file.")
            else:
                rows, more = _excerpt(text, page)
                lines.extend(rows or ["Empty file."])
                self._pages(links, entry, page, more)
        else:
            lines.append("Preview unavailable. Limit 1 MiB for text, 12 MiB for Office, PDF and images.")
        links.append(self._up(entry))
        return lines, links

    def _pages(self, links, item, page, more):
        if page:
            links.append(self._link("PREV", "file", item, page - 1))
        if more:
            links.append(self._link("NEXT", "file", item, page + 1))

    def _query(self, scope, query):
        if scope:
            self.fs.check(scope)
        self._record("Compose a search in " + _location(scope))
        lines = [
            "SEARCH · " + _location(scope),
            f"QUERY [{query.text}]",
            "Enter the exact term. Use a matching group or word when available, otherwise LETTER or DIGIT. Use SPACE between words.",
            "Use SEARCH BOTH for names and text, SEARCH NAMES for file and folder names, SEARCH TEXT for contents. "
            "Resume this branch with RESUME."
            if query.text.strip()
            else "Search options appear after the first non-space character.",
            "Literal, case-insensitive matches. Text search covers UTF-8 text files up to 1 MiB and supported Office previews up to 12 MiB.",
            *self._instructions(scope),
        ]
        links = []
        if query.text.strip():
            links.extend(
                [
                    self._link("SEARCH BOTH", "scan", scope, query, "both"),
                    self._link("SEARCH NAMES", "scan", scope, query, "names"),
                    self._link("SEARCH TEXT", "scan", scope, query, "text"),
                ]
            )
        links.extend(self._link(label, "query", scope, target) for label, target in choices(query))
        links.append(self._link("RESUME", "query", scope, query))
        links.append(self._link("UP · " + _location(scope), "folder", scope))
        return lines, links

    def _scan(self, live, scope, query, content, run=0, page=0):
        if scope:
            self.fs.check(scope)
        key = (scope, query, content, run)
        job = self._scans.get(key)
        if not job:
            if page:
                return ["Search expired. Start again."], [self._link("SEARCH", "query", scope, query)]
            job = self._scans[key] = _Scan(deque())
            if scope:
                job.folders.append(scope)
            else:
                for label in self.fs.roots:
                    try:
                        job.folders.append(self.fs.root(label))
                    except ValueError:
                        job.skipped += 1
            if len(self._scans) > 3:
                self._scans.popitem(last=False)
        self._scans.move_to_end(key)
        method = content
        self._record("Search " + method + " in " + _location(scope))
        if page == len(job.pages):
            job.advance(self.fs, scope, query, content, live)
        hits, examined, skipped, more = job.pages[page]
        lines = [
            f"SEARCH {method.upper()} · {_location(scope)} · [{query.text}]",
            f"Page {page + 1} · {examined} entries checked so far. Hidden and restricted locations excluded.",
        ]
        if content != "names":
            lines.append(
                "UTF-8 text files up to 1 MiB and extracted DOCX, PPTX and XLSX text. First matching line per file. Formulas and drawings excluded."
            )
        lines.append(
            "Open matching entries to verify them. Cite the location, version and line. SEARCH AGAIN starts a fresh scan."
        )
        links = []
        for entry, number, section in hits:
            try:
                self.fs.check(entry)
            except (ValueError, OSError):
                skipped += 1
                continue
            label = ("DIR " if entry.directory else "FILE ") + _location(entry)
            if number:
                links.append(self._link(f"{label} · line {number}", "file", entry, section))
            else:
                links.append(self._offer(entry, label))
        if not links:
            lines.append("No matches on this page.")
        if more:
            lines.append("Continue with NEXT even if there are no matches yet.")
            links.append(self._link("NEXT · continue search", "scan", *key, page + 1))
        if page:
            links.append(self._link("PREV", "scan", *key, page - 1))
        lines.append("COVERAGE " + ("PARTIAL" if more or skipped else "COMPLETE within scope"))
        if skipped:
            lines.append(f"Skipped or limited locations/files: {skipped}.")
        links.extend(
            [
                self._link("SEARCH AGAIN", "scan", scope, query, content, run + 1, 0),
                self._link("EDIT QUERY", "query", scope, query),
                self._link("UP · " + _location(scope), "folder", scope),
            ]
        )
        return lines, links

    def listing(self, node):
        with self._navigation:
            return self._nodes[node][0] == "folder"

    def write_target(self, node):
        action, item, *_ = self._nodes[node]
        if action == "folder" and item:
            return item
        if action == "file" and item.size <= MAX_TEXT and _kind(item.name) in ("text", "file"):
            return item
        return None

    def view(self, node, live, search=None):
        if not live():
            raise ValueError
        if search is not None:
            nonce, program = search
            if not self.direct or nonce not in self._scopes:
                raise ValueError
            plan = compile_program(
                program.encode("ascii"), SEARCH, Limits(max_batch_ops=1, max_text_bytes=MAX_BYTES)
            ).plan
            if not plan or len(plan.ops) != 1 or plan.opts != PlanOptions():
                raise ValueError
            op = plan.ops[0]
            term = Query(op.args[0])
            if not term.text.strip():
                raise ValueError
            action, args = (
                "scan",
                (
                    self._scopes[nonce],
                    term,
                    {"files/search": "names", "files/content": "text", "files/find": "both"}[op.op],
                ),
            )
        else:
            action, *args = self._nodes[node]
        if action == "image":
            self._record("Preview " + _location(args[0]))
            raw = _image(self.fs.read(args[0], limit=MAX_RAW))
            return {"mime": "image/jpeg", "data": base64.b64encode(raw).decode("ascii")}
        if action == "scan":
            lines, links = self._scan(live, *args)
        elif action == "query":
            lines, links = self._query(*args)
        elif action == "folder":
            lines, links = self._folder(*args)
        else:
            lines, links = self._file(*args)
        return {"lines": lines, "links": links}
