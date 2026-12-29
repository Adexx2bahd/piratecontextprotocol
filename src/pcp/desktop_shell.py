"""Folder terminal. All navigation including free command input is side-effect free."""

from __future__ import annotations

import hashlib
import re
import shlex
import threading
from collections import OrderedDict

from pcp.desktop_cli import (
    MAX_INPUT,
    CommandError,
    CommandLine,
    Creation,
    Report,
    parse,
    path_argument,
    path_slot,
)
from pcp.desktop_commands import MAX_TOTAL, Command, FolderCommands
from pcp.desktop_computer import MAX_CHILDREN, Computer
from pcp.desktop_data import _kind
from pcp.desktop_fs import Entry
from pcp.desktop_query import MAX_BYTES, Query, choices
from pcp.identifiers import generate_cap, is_valid_nonce
from pcp.nbl import Limits, PlanOptions, compile_program
from pcp.nbl.schema import registry_from_manifest

RUN = registry_from_manifest(
    [
        {"name": "terminal/run", "effect": "READ", "parameters": {"command": "TEXT"}},
        {"name": "terminal/at", "effect": "READ", "parameters": {"scope": "TEXT", "command": "TEXT"}},
    ],
    "folder-terminal",
)


def command_text(raw):
    plan = compile_program(raw.encode("ascii"), RUN, Limits(max_batch_ops=1, max_text_bytes=MAX_INPUT)).plan
    if not plan or len(plan.ops) != 1 or plan.opts != PlanOptions():
        raise ValueError
    return plan.ops[0].args


class FolderTerminal(Computer):
    """The same authorized tree backs browsing, search, commands and previews."""

    def __init__(self, fs, *, write):
        super().__init__(fs)
        self.commands = FolderCommands(fs)
        self.writer = FolderWriter(self) if write else None

    def _path_choices(self, query, cwd, picked, slot, folder, start, expected):
        """Insert one visible path, scoped to this keyboard and this directory."""
        base = cwd or self.fs.root("Folder")
        folder = folder or base
        if folder.parts[: len(base.parts)] != base.parts:
            raise ValueError
        try:
            entries, truncated = self.fs.children(folder, limit=MAX_CHILDREN)
        except (ValueError, OSError):
            return ["Path choices unavailable. Reopen the folder or continue typing."], []
        if slot == "folder":
            entries = [e for e in entries if e.directory]
        links = []
        stamp = hashlib.sha256()
        for item in entries:
            stamp.update(item.name.encode() + b"\0" + item.version.encode() + b"\0")
        current = stamp.hexdigest()[:16]
        if expected and expected != current:
            return ["Directory changed. Reopen the path choices."], [
                self._link("RELOAD PATHS", "type", query, cwd, picked, folder)
            ]
        if folder != base:
            links.append(self._link("UP ONE LEVEL", "type", query, cwd, picked, self.fs.parent(folder)))
        page = entries[start : start + 8]
        here = "/".join(folder.parts[len(base.parts) :]) or "."
        lines = [
            f"PATHS · {here}/ · PICK inserts a quoted argument. INTO shows a subfolder. Check the command before RUN."
        ]
        if truncated:
            lines.append("PARTIAL · Some items are outside the listing limit.")
        if not page:
            lines.append("No matching entries in this folder.")
        for pos, entry in enumerate(page, 1):
            kind = "DIR" if entry.directory else "FILE"
            lines.append(f"{pos} │ {kind} {entry.name}")
            if entry.directory:
                links.append(self._link(f"INTO {pos}", "type", query, cwd, picked, entry))
                if slot not in ("folder", "either"):
                    continue
            try:
                token = path_argument(query.text, entry.parts[len(base.parts) :])
                value = query.extend(token + (" " if slot == "first" else ""))
            except ValueError:
                lines.append(f"Item {pos} does not fit the command line. Use BROWSE for inspection.")
                continue
            verified = (*picked, (len(value.text), entry))
            links.append(self._link(f"PICK {pos}", "type", value, cwd, verified))
        if start:
            links.append(self._link("PREVIOUS PATHS", "type", query, cwd, picked, folder, start - 8, current))
        if start + 8 < len(entries):
            links.append(self._link("MORE PATHS", "type", query, cwd, picked, folder, start + 8, current))
        return lines, links

    def _compose(self, query, editor, cwd=None, picked=(), folder=None, start=0, expected=None):
        links = []
        lines = [
            "COMMAND LINE [" + query.text + "]",
            "Choose letters, groups, SPACE or SYMBOLS. RUN reads or previews. UNDO edits this branch.",
        ]
        if query.text.strip():
            links.append(self._link("RUN", "run", query.text, None, 0, None, cwd, picked))
            links.append(self._link("CLEAR COMMAND", "type", Query(), cwd))
        slot = path_slot(query.text)
        if slot:
            details, actions = self._path_choices(query, cwd, picked, slot, folder, start, expected)
            lines.extend(details)
            links.extend(actions)
        if not query.text:
            for cmd in (
                "ls -lS | head -n 3",
                "find . -type f",
                "du -a",
                "cd ",
                "cat ",
                "grep -in ",
                "grep -rin ",
                "wc -l ",
                "head -n ",
                "tail -n ",
                "diff -u ",
                "cmp ",
                "sha256sum ",
                "doc ",
                "xlsx sheets ",
                "pdftotext ",
                "zipinfo ",
                "csv preview ",
                "csv columns ",
                "csv stats ",
                "json get ",
                "mkdir ",
                "cp ",
            ):
                if not editor and cmd in ("mkdir ", "cp "):
                    continue
                links.append(self._link("START " + cmd.strip(), "type", query.extend(cmd), cwd))
        elif not query.text.endswith(" "):
            for op in (" | sort", " | uniq -c", " | head -n 10", " | wc -l", " | grep -i "):
                if len((query.text + op).encode()) <= MAX_BYTES:
                    links.append(self._link("PIPE " + op[3:].strip(), "type", query.extend(op), cwd, picked))
        for label, q in choices(query):
            retained = tuple(pair for pair in picked if pair[0] <= len(q.text))
            links.append(self._link(label, "type", q, cwd, retained))
        links.append(self._link("RESUME", "type", query, cwd, picked, folder, start, expected))
        return lines, links

    def _tools(self, entry):
        # Bind the original identity as well as quoting the literal relative
        # path. Never interpolate a name into a pipeline or a link caption.
        path = shlex.quote("./" + "/".join(entry.parts))
        options = [("FILE INFO", "stat"), ("FILE TYPE", "file")]
        if entry.size <= 32 * 1024**2:
            options.append(("SHA256", "sha256sum"))
        if entry.size <= 12 * 1024**2 and _kind(entry.name) == "pdf":
            options.extend([("PDF INFO", "pdfinfo"), ("PDF TEXT", "pdftotext")])
        elif entry.size <= 12 * 1024**2 and entry.name.lower().endswith(".zip"):
            options.append(("ZIP LIST", "zipinfo"))
        elif entry.size <= 12 * 1024**2 and _kind(entry.name) == "office":
            options.append(("DOCUMENT TEXT", "doc"))
            if entry.name.lower().endswith(".xlsx"):
                options.append(("SHEETS", "xlsx sheets"))
        elif entry.size <= 1024**2 and _kind(entry.name) in ("text", "file"):
            suffix = entry.name.rpartition(".")[2].lower()
            if suffix in ("csv", "tsv"):
                options.extend(
                    [
                        ("TABLE PREVIEW", suffix + " preview"),
                        ("TABLE COLUMNS", suffix + " columns"),
                        ("COUNT ROWS", suffix + " count"),
                    ]
                )
            elif suffix == "json":
                options.extend(
                    [
                        ("JSON KEYS", "json keys"),
                        ("JSON LENGTH", "json length"),
                        ("JSON PRETTY", "json pretty"),
                    ]
                )
            options.extend(
                [
                    ("FIRST LINES", "head -n 20"),
                    ("LAST LINES", "tail -n 20"),
                    ("WORD COUNT", "wc"),
                    ("NUMBER LINES", "nl"),
                ]
            )
        links = []
        for label, command in options:
            full = command + " " + path
            try:
                stages = parse(full)
            except CommandError:
                continue
            if len(stages) == 1 and stages[0][-1] == "./" + "/".join(entry.parts):
                links.append(self._link(label, "run", full, entry))
        return links

    def _browse(self, node, live, mode, args):
        page = super().view(node, live)
        if "mime" in page:
            return page
        page["lines"].insert(0, "PCP FOLDER TERMINAL · " + mode.upper())
        if mode == "file":
            page["links"][:0] = self._tools(args[0])
        return page

    def _column_tools(self, command, entry, output):
        links = []
        if entry and command.startswith("zipinfo ") and len(parse(command)) == 1:
            path = shlex.quote("./" + "/".join(entry.parts))
            for index in re.findall(r"^([0-9]{1,4}) │ TEXT │ ", output, re.M)[:25]:
                text = f"ziptext {index} {path}"
                if len(text.encode()) <= MAX_INPUT:
                    links.append(self._link(f"ZIP ITEM {index}", "run", text, entry))
        if entry and command.startswith("xlsx preview "):
            number = parse(command)[0][2]
            path = shlex.quote("./" + "/".join(entry.parts))
            for label, verb in [("TABLE COLUMNS", "columns"), ("COUNT ROWS", "count")]:
                text = f"xlsx {verb} {number} {path}"
                if len(text.encode()) <= MAX_INPUT:
                    links.append(self._link(label, "run", text, entry))
        if entry and command.startswith(("csv columns ", "tsv columns ", "xlsx sheets ", "xlsx columns ")):
            path = shlex.quote("./" + "/".join(entry.parts))
            args = parse(command)[0]
            for line in output.splitlines()[:25]:
                index, sep, header = line.partition(" │ ")
                if not sep or not index.isascii() or not index.isdigit():
                    continue
                safe = "".join(c if c.isprintable() else " " for c in header)
                if args[1] == "sheets":
                    text = f"xlsx preview {index} {path}"
                    if len(text.encode()) <= MAX_INPUT:
                        links.append(self._link(f"SHEET {index} · {safe}", "run", text, entry))
                    continue
                field = f"{args[2]} {index}" if args[0] == "xlsx" else index
                for label, verb in [("COLUMN", "column"), ("STATS", "stats")]:
                    text = f"{args[0]} {verb} {field} {path}"
                    if len(text.encode()) <= MAX_INPUT:
                        links.append(self._link(f"{label} {index} · {safe}", "run", text, entry))
        return links

    def _run(self, live, command, entry=None, page=0, expected=None, cwd=None, picked=()):
        cli = CommandLine(self.fs, live, cwd=cwd, picked=(item for _, item in picked))
        links = []
        if entry:
            self.fs.check(entry)
        try:
            for _, item in picked:
                self.fs.check(item)
            output, plan = cli.run(command, page=page, expected=expected)
            for _, item in picked:
                self.fs.check(item)
        except (ValueError, OSError) as exc:
            if page or expected:
                links.append(self._link("RUN AGAIN", "run", command, entry, 0, None, cwd, picked))
            message = str(exc) if isinstance(exc, CommandError) else "Unavailable item or invalid argument."
            return ["COMMAND REJECTED · " + message], links, None, cwd
        if cli.opened:
            lines, links = self._folder(cli.opened)
            return ["COMMAND " + command, *lines], links, None, cli.opened
        if entry:
            self.fs.check(entry)
            links.append(self._link("BACK TO FILE", "file", entry))
        if plan is None:
            if page:
                links.append(self._link("PREV", "run", command, entry, page - 1, cli.stamp, cwd, picked))
            if page + 1 < cli.page_count:
                links.append(self._link("NEXT", "run", command, entry, page + 1, cli.stamp, cwd, picked))
            links.extend(self._column_tools(command, entry, output[1]))
            if entry and cli.next_pdf and page + 1 == cli.page_count:
                path = shlex.quote("./" + "/".join(entry.parts))
                more = f"pdftotext -f {cli.next_pdf} {path}"
                if cli.next_pdf <= 4096 and len(more.encode()) <= MAX_INPUT:
                    links.append(self._link(f"NEXT PDF PAGES · from page {cli.next_pdf}", "run", more, entry))
            if len(command.encode()) <= MAX_BYTES:
                links.append(self._link("EDIT COMMAND", "type", Query(command), cwd, picked))
            if cli.can_save and (name := cli.report_name()):
                new = command + " | save " + shlex.quote(name)
                if len(new.encode()) <= MAX_INPUT:
                    links.append(
                        self._link(f"SAVE REPORT · preview {name}", "run", new, entry, 0, None, cwd, picked)
                    )
        return ["COMMAND " + command, *output], links, plan, cwd

    def view(self, node, live, search=None, *, editor=False):
        if not live() or node not in self._nodes:
            raise ValueError
        root = self.fs.root("Folder")
        mode, *args = self._nodes[node]
        cwd = None
        if search is not None:
            mode = "run"
            *scope, text = command_text(search[1])
            if scope:
                # The working directory belongs to an issued, empty keyboard
                # in this grant. No remote request can name an OS directory.
                route = self._nodes.get(scope[0])
                if (
                    not route
                    or len(route) != 3
                    or route[:2] != ("type", Query())
                    or not isinstance(route[2], Entry)
                ):
                    raise ValueError
                cwd = route[2]
                self.fs.check(cwd)
            args = [text, None, 0, None, cwd]
        elif mode == "folder" and args[0] is None:
            mode = "home"
        plan = None
        if mode == "home":
            lines = [
                "PCP FOLDER TERMINAL · HOME",
                "BROWSE opens the selected folder. SEARCH checks names or text by link. FILE LIST sorts and groups files.",
                "Use INSPECT for file tools. On Excel files choose SHEETS first. TABLE COLUMNS offers individual column statistics.",
                "TREE, RECENT FILES and DUPLICATES include subfolders. Duplicate checks compare actual file bytes.",
                "COPY BY MONTH previews dated copies of photos, using the last modified date in UTC.",
                "COMMAND LINE accepts typed commands and pipelines. COMMAND HELP lists supported syntax.",
                "After a START preset, PICK inserts a file or directory. INTO browses deeper. RUN executes the displayed command.",
            ]
            links = [
                self._link("BROWSE", "folder", root),
                self._link("SEARCH", "query", root, Query()),
                self._link("FILE LIST", "files", Command()),
                self._link("LARGEST FILES", "files", Command(order="SIZE", limit=3)),
                self._link("RECENT FILES", "files", Command(order="DATE", recursive=True, limit=10)),
                self._link("TREE", "run", "tree"),
                self._link("DUPLICATES", "run", "duplicates"),
                self._link("DISK USAGE", "run", "du -ah"),
                self._link("FILE TYPES", "files", Command(recursive=True, group="EXTENSION", order="SIZE")),
                self._link("GROUP MONTH", "files", Command(kind="PHOTOS", group="MONTH")),
                self._link("COPY BY MONTH", "files", Command(kind="PHOTOS", preview=True)),
                self._link("COMMAND HELP", "run", "help"),
            ]
        elif mode == "files":
            details, options, plan = self.commands.view(args[0], live, inspect=True)
            lines = ["PCP FOLDER TERMINAL · FILES", *details]
            links = [
                self._link(label, "file" if isinstance(cmd, Entry) else "files", cmd)
                for label, cmd in options
            ]
        elif mode == "type":
            cwd = args[1] if len(args) > 1 else None
            details, links = self._compose(args[0], editor, *args[1:])
            lines = ["PCP FOLDER TERMINAL · TYPE", *details]
        elif mode == "run":
            details, links, plan, cwd = self._run(live, *args)
            lines = ["PCP FOLDER TERMINAL · RUN", *details]
        else:
            page = self._browse(node, live, mode, args)
            if "mime" in page:
                return page
            lines, links = page["lines"], page["links"]
            if mode == "folder":
                cwd = args[0]
        if cwd and cwd.parts:
            self.fs.check(cwd)
            lines.insert(1, "WORKING DIRECTORY · " + "/".join(cwd.parts) + "/")
            links.append(self._link("RUN HERE", "type", Query(), cwd))
            if mode != "type":
                links.extend(
                    self._link(label, "run", cmd, None, 0, None, cwd)
                    for label, cmd in (
                        ("TREE HERE", "tree"),
                        ("LARGEST HERE", "largest"),
                        ("RECENT HERE", "recent"),
                    )
                )
        if mode != "type":
            links.append(self._link("COMMAND LINE", "type", Query()))
        if mode != "home":
            links.append(self._link("TERMINAL", "folder", None))
        self._record("Terminal · " + mode)
        page = {"lines": lines, "links": links}
        if editor and self.writer and plan:
            page["target"] = ["plan", self.writer.bind(plan)]
        return page


class FolderWriter:
    """The only write operation applies an immutable plan once. No note or file editor rights."""

    saved = None

    def __init__(self, terminal):
        self.terminal = terminal
        self.cap = generate_cap()
        self.state = 0
        self.activity = terminal.activity
        self.plans = OrderedDict()
        self.results = {}
        self.remaining = MAX_TOTAL
        self.lock = threading.Lock()
        self.closed = False

    def bind(self, plan):
        with self.lock:
            if self.closed:
                raise ValueError
            key = generate_cap()
            self.plans[key] = plan
            if len(self.plans) > 64:
                self.plans.popitem(last=False)
            return key

    def close(self):
        with self.lock:
            self.closed = True
            self.plans.clear()
            self.results.clear()

    def apply(self, nonce, program, live):
        def outcome(status, code, message=None):
            return dict(status=status, code=code, state=self.state, id=None, note=message, target=None)

        with self.lock:
            if self.closed or not live() or not is_valid_nonce(nonce):
                return outcome(404, "NOT_FOUND")
            if nonce in self.results:
                original, result = self.results[nonce]
                if program is not None and program != original:
                    return outcome(409, "NONCE_REUSE")
                if result["status"] == 200:
                    return dict(result, code="ALREADY_APPLIED" if program else "RECEIPT")
                return result
            if program is None:
                return outcome(404, "NOT_FOUND")
            match = re.fullmatch(r"terminal/apply/([A-Za-z0-9_-]{22})", program)
            if not match:
                return outcome(403, "TERMINAL_ONLY")
            if len(self.results) >= 128:
                return outcome(409, "SESSION_LIMIT")
            plan = self.plans.pop(match[1], None)
            if not plan:
                return outcome(409, "PLAN_UNAVAILABLE")
            # Reserve before touching disk. An interrupted group may have left
            # some verified outputs, so even failed attempts count towards the cap.
            amount = plan.total_bytes
            if amount > self.remaining:
                return outcome(409, "SESSION_COPY_LIMIT")
            self.remaining -= amount
            self.results[nonce] = (program, outcome(503, "UNVERIFIED"))
            try:
                if isinstance(plan, (Creation, Report)):
                    message = plan.execute(self.terminal.fs, live)
                else:
                    message = self.terminal.commands.execute(plan, live)
            except (ValueError, OSError) as exc:
                if isinstance(exc, ValueError) and str(exc).startswith("Copy incomplete."):
                    result = outcome(503, "COPY_INCOMPLETE", str(exc))
                else:
                    result = outcome(409, "PLAN_UNAVAILABLE")
            else:
                self.state += 1
                result = outcome(200, "PLAN_APPLIED", message)
            self.results[nonce] = (program, result)
            self.terminal._record("Terminal · " + (result["note"] or result["code"]))
            return result
