"""Portable command lines over an approved SafeFS. No command reaches an OS interpreter."""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import re
import shlex
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import groupby

from pcp import desktop_documents as office
from pcp.desktop_extract import pdf_rows, zip_rows
from pcp.desktop_formats import CommandError, json_rows, require, table_rows
from pcp.desktop_fs import Entry

# An explicit denial has priority over all verbs, including stages after a pipe.
DENY = frozenset(
    "sudo su doas runas pkexec rm rmdir unlink del erase mv move ren rename shred truncate "
    "remove-item clear-content set-content format mkfs diskutil diskpart dd mount umount chown chmod "
    "icacls chflags kill pkill killall taskkill shutdown reboot halt net useradd passwd reg sc launchctl "
    "systemctl apt brew pip npm ssh scp sftp curl wget nc netcat nmap invoke-webrequest "
    "exec eval xargs env source open start cmd powershell pwsh wscript cscript osascript sh bash zsh "
    "fish dash python python3 ruby perl node java make".split()
)
FILTERS = frozenset("grep sort uniq head tail wc cut nl csv tsv json".split())
READ = (
    frozenset(
        "pwd ls du stat find tree recent largest duplicates file cat echo diff cmp sha256sum doc xlsx pdfinfo pdftotext zipinfo ziptext help".split()
    )
    | FILTERS
)
WRITE = frozenset(("mkdir", "cp"))
HELP = [
    "Relative paths only. Quote spaces. Use up to six stages separated by a pipe.",
    "pwd, cd folder, ls [-lhSrt] [path], stat path, file path, du [-ahs] [path], tree [-d] [-L depth] [path]",
    "cd opens a folder on this branch. Use RUN HERE or the displayed terminal/at template there. UP goes back.",
    "find [path] [-type f|d] [-name glob|-iname glob] [-size +1M] [-maxdepth 2] [-mtime -7]",
    "recent|largest [-n N] [path], duplicates [path], sha256sum file, cmp file file, diff [-u] file file",
    "cat [-n] file, echo text, grep [-irnvlcF] literal [path], head/tail [-n N] [file], wc [-lwc] [file]",
    "sort [-nru], uniq [-c], nl, cut -d delimiter -f N. Text input must be UTF-8.",
    "csv|tsv columns|preview|count [file], csv|tsv column|stats|sum COLUMN [file] (name or number from 1)",
    "json keys|length|pretty [file], json get /items/0/name [file]. Lists start at 0.",
    "doc file.docx|file.pptx|file.xlsx, xlsx sheets file.xlsx, xlsx preview|columns|count SHEET file.xlsx",
    "xlsx column|stats|sum SHEET COLUMN file.xlsx. Visible sheets and columns start at 1. No formulas.",
    "pdfinfo file.pdf, pdftotext [-f FIRST] [-l LAST] file.pdf. Read up to eight pages at once. No OCR.",
    "zipinfo file.zip lists visible files. ziptext NUMBER file.zip reads one UTF-8 TEXT item without unpacking to disk.",
    "End a pipeline with | save report.txt to preview a new .txt or .md file. No overwriting.",
    "Examples: ls -lS | head -n 3   •   cat report.txt | grep -i total | wc -l",
]
MAX_INPUT = 512
MAX_OUTPUT = 12000
MAX_FILE = 1024 * 1024
MAX_COMPARE = 32 * MAX_FILE
MAX_INSPECTED = 256
MAX_READ_BYTES = 48 * MAX_FILE
MAX_ROWS = 50000
COPY_TYPES = frozenset(
    "txt md csv tsv json log pdf png jpg jpeg heic heif gif webp tif tiff bmp avif dng mp3 wav mp4 mov".split()
)


def parse(text):
    require(isinstance(text, str) and text.isprintable() and 0 < len(text.encode()) <= MAX_INPUT)
    require(not any(c in text for c in "<>\\\x60"), "Blocked shell syntax.")
    # Allow punctuation inside quoted data such as 'Research & Development'.
    # There is no shell expansion or command chaining.
    quote = None
    for char in text:
        if quote:
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
        else:
            require(char not in ";&$", "Blocked shell syntax.")
    lexer = shlex.shlex(text, posix=True, punctuation_chars="|")
    lexer.whitespace_split = True
    lexer.commenters = ""
    stages = [[]]
    try:
        for token in lexer:
            if token == "|":
                stages.append([])
            else:
                require("|" not in token)
                stages[-1].append(token)
    except ValueError:
        raise CommandError("Invalid quoting or pipe.") from None
    require(len(stages) <= 6 and all(0 < len(args) <= 32 for args in stages))
    for index, (name, *_) in enumerate(stages):
        require(name.casefold().removesuffix(".exe") not in DENY, "Blocked command.")
        if name == "save" and index and index == len(stages) - 1:
            require(len(stages[index]) == 2, "Use | save output.txt at the end of a read pipeline.")
            continue
        allowed = FILTERS if index else READ if len(stages) > 1 else READ | WRITE | {"cd"}
        require(name in allowed, "Unsupported command or pipeline stage. Run help for available commands.")
    return stages


@dataclass(frozen=True)
class Creation:
    folder: Entry
    name: str
    source: Entry | None = None

    @property
    def total_bytes(self):
        return self.source.size if self.source else 0

    def execute(self, fs, live):
        require(live())
        if self.source is None:
            result = fs.mkdir(self.folder, self.name)
            fs.check(result)
            return "Created folder " + "/".join(result.parts)
        result = fs.copy(self.source, self.folder, name=self.name, live=live)
        return f"Copied {result.size} bytes to {'/'.join(result.parts)}. Original unchanged."


@dataclass(frozen=True)
class Report:
    """Only the exact, fully visible preview can be written to a new file."""

    folder: Entry
    name: str
    text: str = field(repr=False)
    command: str = field(repr=False)
    cwd: Entry

    @property
    def total_bytes(self):
        return len(self.text.encode())

    def execute(self, fs, live):
        # A report can depend on any number of rows. Recompute it and reject
        # a changed result or destination instead of silently publishing it.
        _, current = CommandLine(fs, live, cwd=self.cwd).run(self.command)
        require(current == self and live())
        result = fs.write(self.folder, self.text, name=self.name)
        require(fs.read(result, limit=MAX_OUTPUT) == self.text.encode())
        return f"Saved {result.size} bytes to {_path(result)}. Original files unchanged."


def _parts(path):
    if path == ".":
        return []
    parts = path.removeprefix("./").split("/")
    require(
        len(parts) <= 16
        and all(
            p and p == p.strip() and not p.startswith((".", "~")) and not any(c in p for c in ":*?[]")
            for p in parts
        ),
        "Use visible relative paths inside the selected folder.",
    )
    return parts


def path_slot(command):
    """Which existing item can be inserted safely at this argument boundary?"""
    if not command.endswith(" "):
        return None
    try:
        stages = parse(command)
    except CommandError:
        return None
    if len(stages) != 1:
        return None
    name, *args = stages[0]
    if name in ("ls", "cd", "tree", "recent", "largest", "duplicates", "du", "find"):
        return "folder" if not args else None
    if name in ("cp", "diff", "cmp"):
        if name == "diff" and args[:1] == ["-u"]:
            args = args[1:]
        if not args:
            return "first"
        if len(args) == 1:
            return "folder" if name == "cp" else "file"
    if (
        name in ("cat", "nl", "wc", "sha256sum", "doc", "stat", "file", "pdfinfo", "pdftotext", "zipinfo")
        and not args
    ):
        return "file"
    if name == "ziptext" and len(args) == 1:
        return "file"
    if name in ("head", "tail") and (not args or len(args) == 2 and args[0] == "-n"):
        return "file"
    if name == "grep" and sum(not v.startswith("-") for v in args) == 1:
        return "either" if any(v.startswith("-") and "r" in v for v in args) else "file"
    if name in ("csv", "tsv", "xlsx", "json") and args:
        if args[0] == "sheets" and name == "xlsx" and len(args) == 1:
            return "file"
        extra = int(name == "xlsx")
        if args[0] in ("count", "columns", "preview", "keys", "length", "pretty") and len(args) == 1 + extra:
            return "file"
        if args[0] in ("get", "sum", "stats", "column") and len(args) == 2 + extra:
            return "file"
    return None


def path_argument(command, parts):
    """Return one literal argument only when it round-trips the command parser."""
    relative = "./" + "/".join(parts)
    text = shlex.quote(relative)
    require(_parts(relative) == list(parts))
    stages = parse(command)
    require(len(stages) == 1 and parse(command + text) == [[*stages[0], relative]])
    return text


def _flags(args, allowed):
    flags = set()
    while args and args[0].startswith("-"):
        token = args.pop(0)
        if token == "--":
            break
        require(len(token) > 1 and set(token[1:]) <= set(allowed))
        flags.update(token[1:])
    return flags


def _number(value):
    require(value.isascii() and value.isdigit() and len(value) <= 4 and 1 <= int(value) <= 4096)
    return int(value)


def _key(line):
    match = re.match(r"\s*(-?[0-9]{1,20}(?:[.][0-9]+)?)", line)
    return float(match[1]) if match else 0


def _path(entry):
    return "/".join(entry.parts) or "."


def _when(ns):
    try:
        return datetime.fromtimestamp(ns // 10**9, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        raise CommandError("Modification time unavailable.") from None


def _size(n, human):
    if not human:
        return str(n)
    for suffix in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or suffix == "TiB":
            return f"{n} B" if suffix == "B" else f"{n:.1f} {suffix}"
        n /= 1024


def _count_flag(args, default=10):
    if args and args[0] == "-n":
        require(len(args) >= 2)
        value = _number(args[1])
        del args[:2]
        return value
    return default


def _comparison(clause, units):
    m = re.fullmatch(r"([+-]?)([0-9]{1,14})([A-Za-z]?)", clause)
    require(m and m[3].lower() in units)
    bound = int(m[2]) * units[m[3].lower()]
    return lambda n: n > bound if m[1] == "+" else n < bound if m[1] == "-" else n == bound


def _pages(rows):
    """Split without losing the tail of a long line or cutting UTF-8 code points."""
    parts = []
    length = 0
    for value in rows:
        raw = value.encode()
        if parts and (len(parts) == 240 or length + 1 + len(raw) > MAX_OUTPUT):
            yield "\n".join(parts)
            parts, length = [], 0
        while len(raw) > MAX_OUTPUT:
            part = raw[:MAX_OUTPUT].decode("utf-8", errors="ignore")
            yield part
            raw = raw[len(part.encode()) :]
        length += len(raw) + bool(parts)
        parts.append(raw.decode())
    if parts:
        yield "\n".join(parts)


class CommandLine:
    def __init__(self, fs, live, *, cwd=None, picked=()):
        self.fs = fs
        self.live = live
        self.root = cwd if cwd is not None else fs.root("Folder")
        require(self.root.directory and self.root.root == "Folder")
        self.opened = None
        self.picked = {item.parts: item for item in picked}

    def _active(self):
        require(self.live() and time.monotonic() < self.deadline, "Command expired. Try a smaller folder.")

    def _children(self, entry):
        self._active()
        require(entry.directory)
        if entry in self.visited:
            return list(self.visited[entry])
        require(
            len(self.visited) < 96 and self.scanned < 4096, "Scan limit reached. Choose a smaller folder."
        )
        children, more = self.fs.children(entry, limit=4096 - self.scanned)
        self.scanned += len(children)
        self.truncated |= more
        self.visited[entry] = tuple(children)
        return children

    def _resolve(self, parts):
        entry = self.root
        for part in parts:
            child = next((x for x in self._children(entry) if x.name == part), None)
            require(child is not None, "Path unavailable in the selected folder.")
            if child.parts in self.picked:
                require(child == self.picked[child.parts], "A picked item changed. Choose it again.")
            entry = child
        return entry

    def _destination(self, path, source=None):
        dest = _parts(path)
        require(dest)
        parent, name = self._resolve(dest[:-1]), dest[-1]
        entries = self._children(parent)
        matches = [x for x in entries if x.name.casefold() == name.casefold()]
        existing = next((x for x in matches if x.name == name), None)
        if not existing:
            require(len(matches) <= 1, "Several destinations match. Use the exact name.")
            existing = next(iter(matches), None)
        if source and existing and existing.directory:
            if existing.parts in self.picked:
                require(existing == self.picked[existing.parts], "The picked destination changed.")
            parent, name = existing, source.name
            entries = self._children(parent)
        require(
            not self.truncated and not any(x.name.casefold() == name.casefold() for x in entries),
            "Destination already exists or could not be verified.",
        )
        self.fs.check_destination(parent, name)
        return parent, name

    def _plan(self, verb, args):
        require(len(args) == (2 if verb == "cp" else 1))
        source = self._resolve(_parts(args[0])) if verb == "cp" else None
        parent, name = self._destination(args[-1], source)
        label = "/".join((*parent.parts, name))
        if source:
            ext = source.name.rpartition(".")[2].casefold()
            require(
                not source.directory
                and source.size <= 32 * 1024**2
                and ext in COPY_TYPES
                and source.name.casefold().endswith("." + ext)
                and name.casefold().endswith("." + ext),
                "Copy requires a supported document or media file up to 32 MiB with unchanged extension.",
            )
            line = f"COPY {_path(source)} → {label} · {source.size} bytes"
        else:
            line = f"CREATE FOLDER {label}"
        return [line, "Preview only. Existing items will never be replaced."], Creation(parent, name, source)

    def _walk(self, folder, *, maxdepth=None, depth=1):
        for entry in self._children(folder):
            yield entry
            if entry.directory and (maxdepth is None or depth < maxdepth):
                if depth >= 13:
                    self.truncated = True
                    continue
                try:
                    yield from self._walk(entry, depth=depth + 1, maxdepth=maxdepth)
                except CommandError:
                    raise
                except (ValueError, OSError):
                    self.truncated = True

    def _find(self, entry, args):
        predicates = []
        depth = None
        now = time.time_ns()
        while args:
            require(len(args) >= 2)
            flag, value = args.pop(0), args.pop(0)
            if flag in ("-name", "-iname"):
                require(1 <= len(value) <= 120)
                if flag == "-iname":
                    predicates.append(
                        lambda x, glob=value.casefold(): fnmatch.fnmatchcase(x.name.casefold(), glob)
                    )
                else:
                    predicates.append(lambda x, glob=value: fnmatch.fnmatchcase(x.name, glob))
            elif flag == "-maxdepth":
                depth = _number(value)
                require(depth <= 13, "Maximum search depth is 13.")
            elif flag == "-size":
                compare = _comparison(value, {"": 1, "b": 1, "c": 1, "k": 1024, "m": 1024**2, "g": 1024**3})
                predicates.append(lambda x, ok=compare: not x.directory and ok(x.size))
            elif flag == "-mtime":
                compare = _comparison(value, {"": 1})
                predicates.append(lambda x, ok=compare: ok((now - self.fs.modified(x)) // 86_400_000_000_000))
            else:
                require(flag == "-type" and value in ("d", "f"))
                predicates.append(lambda x, directory=value == "d": x.directory == directory)
        candidates = self._walk(entry, maxdepth=depth) if entry.directory else [entry]
        return [_path(x) for x in candidates if all(ok(x) for ok in predicates)]

    def _listing(self, verb, args):
        flags = (
            _flags(args, {"ls": "lhSrt1", "du": "ahs", "stat": "", "file": ""}[verb])
            if verb != "find"
            else set()
        )
        path = args.pop(0) if args and (verb != "find" or not args[0].startswith("-")) else "."
        entry = self._resolve(_parts(path))
        if verb == "find":
            return self._find(entry, args)
        require(not args)
        if verb == "du":
            files = [x for x in self._walk(entry) if not x.directory] if entry.directory else [entry]
            rows = []
            if "a" in flags and "s" not in flags:
                rows = [f"{_size(x.size, 'h' in flags)}\t{_path(x)}" for x in files]
            return rows + [f"{_size(sum(x.size for x in files), 'h' in flags)}\t{_path(entry)}"]
        if verb == "stat":
            ns = self.fs.modified(entry)
            return [
                f"{_path(entry)} · {'folder' if entry.directory else 'file'} · {entry.size} bytes · modified_ns {ns} · UTC {_when(ns)}"
            ]
        if verb == "file":
            return [f"{_path(entry)} · {self._file_type(entry)} · {entry.size} bytes"]
        entries = self._children(entry) if entry.directory else [entry]
        if "S" in flags:
            entries.sort(key=lambda x: -x.size)
        elif "t" in flags:
            require(len(entries) <= 256, "Sort by date supports up to 256 entries.")
            entries.sort(key=lambda x: -self.fs.modified(x))
        if "r" in flags:
            entries.reverse()
        return [
            (f"{_size(x.size, 'h' in flags)}\t" if "l" in flags else "")
            + x.name
            + ("/" if x.directory else "")
            for x in entries
        ]

    def _file_type(self, entry):
        if entry.directory:
            return "folder"
        if entry.size > MAX_FILE:
            return "type not inspected above 1 MiB"
        raw = self.fs.read(entry, limit=MAX_FILE)
        for marker, kind in [
            (b"%PDF-", "PDF"),
            (b"\x89PNG\r\n\x1a\n", "PNG"),
            (b"\xff\xd8\xff", "JPEG"),
            (b"PK\x03\x04", "ZIP container"),
        ]:
            if raw.startswith(marker):
                return kind + " signature"
        try:
            if b"\x00" not in raw:
                raw.decode("utf-8-sig")
                return "UTF-8 text" if raw else "empty"
        except UnicodeDecodeError:
            pass
        return "binary or non-UTF-8"

    def _overview(self, verb, args):
        dirs_only = False
        limit = None
        if verb == "tree":
            while args and args[0] in ("-L", "-d"):
                if args.pop(0) == "-d":
                    dirs_only = True
                else:
                    require(args)
                    limit = _number(args.pop(0))
                    require(limit <= 13, "Maximum tree depth is 13.")
        elif verb in ("recent", "largest"):
            limit = _count_flag(args)
        require(len(args) <= 1)
        root = self._resolve(_parts(args[0])) if args else self.root
        require(root.directory, "Choose a directory.")
        if verb == "tree":
            rows = [_path(root)]
            for entry in self._walk(root, maxdepth=limit):
                if entry.directory or not dirs_only:
                    indent = "  " * (len(entry.parts) - len(root.parts))
                    rows.append(indent + entry.name + ("/" if entry.directory else ""))
            return rows
        files = [x for x in self._walk(root) if not x.directory]
        if verb == "duplicates":
            return self._duplicates(files)
        if verb == "largest":
            files.sort(key=lambda f: (-f.size, _path(f)))
            return [f"{entry.size}\t{_path(entry)}" for entry in files[:limit]]
        dated = []
        for f in files:
            self._active()
            dated.append((self.fs.modified(f), _path(f)))
        dated.sort(key=lambda item: (-item[0], item[1]))
        return [f"{_when(ns)}\t{path}" for ns, path in dated[:limit]]

    def _scan_file(self, entry, limit):
        self._active()
        if (
            entry.size > limit
            or self.read_bytes + entry.size > MAX_READ_BYTES
            or self.read_count >= MAX_INSPECTED
        ):
            self.truncated = True
            return None
        self.read_count += 1
        self.read_bytes += entry.size
        try:
            return self.fs.read(entry, limit=limit)
        except (ValueError, OSError):
            self.truncated = True
            return None

    def _duplicates(self, files):
        sizes = defaultdict(list)
        for f in files:
            sizes[f.size].append(f)
        groups = []
        number = 0
        redundant = 0
        # Compare actual bytes, bounded to one same-size bucket at a time.
        for size in sorted(sizes, reverse=True):
            if len(sizes[size]) < 2:
                continue
            identical = defaultdict(list)
            for entry in sizes[size]:
                raw = self._scan_file(entry, MAX_COMPARE)
                if raw is not None:
                    identical[raw].append(_path(entry))
            for paths in identical.values():
                if len(paths) > 1:
                    number += 1
                    redundant += (len(paths) - 1) * size
                    groups.append(f"Group {number} · {len(paths)} identical files · {size} bytes each")
                    groups.extend("  " + path for path in paths)
        return [
            f"Redundant bytes in verified groups: {redundant}",
            *(groups or ["No identical files verified."]),
        ]

    def _compare(self, verb, args):
        if verb == "diff":
            _flags(args, "u")
        require(len(args) == (1 if verb == "sha256sum" else 2))
        source = [self._resolve(_parts(path)) for path in args]
        limit = MAX_FILE if verb == "diff" else MAX_COMPARE
        content = [self.fs.read(x, limit=limit) for x in source]
        if verb == "sha256sum":
            return [f"{hashlib.sha256(content[0]).hexdigest()}  {_path(source[0])}"]
        if content[0] == content[1]:
            return ["Identical bytes."]
        if verb == "cmp":
            return [f"Different bytes · {len(content[0])} and {len(content[1])} bytes."]
        before, after = [self._decode(raw).splitlines(keepends=True) for raw in content]
        require(
            len(before) * len(after) <= 2000000 and len(before) + len(after) <= 10000,
            "Diff input too large. Compare smaller text files.",
        )
        rows = []
        for change in difflib.unified_diff(before, after, fromfile=_path(source[0]), tofile=_path(source[1])):
            self._active()
            rows.append(change.removesuffix("\n").removesuffix("\r"))
            if not change.endswith("\n"):
                rows.append("[no final newline]")
        return rows or ["Different byte order marks. Decoded text is identical."]

    @staticmethod
    def _decode(raw):
        require(b"\x00" not in raw and raw.count(b"\n") <= MAX_ROWS, "Use a smaller UTF-8 text file.")
        try:
            return raw.decode("utf-8-sig")
        except UnicodeError:
            raise CommandError("This file is not UTF-8 text.") from None

    def _input(self, args, data):
        if data is not None:
            require(not args)
            return data
        require(len(args) == 1)
        raw = self.fs.read(self._resolve(_parts(args[0])), limit=MAX_FILE)
        return self._decode(raw)

    def _grep(self, args, data):
        flags = _flags(args, "invrlcF")
        require(args and args[0] and not {"l", "c"} <= flags)
        term = args.pop(0)
        if "i" in flags:
            term = term.casefold()
        recursive = "r" in flags
        if recursive:
            require(data is None and len(args) <= 1)
            root = self._resolve(_parts(args[0])) if args else self.root
            entries = self._walk(root) if root.directory else [root]
        else:
            require("l" not in flags or data is None)
            entries = [None]
        rows = []
        byte_count = 0
        for entry in entries:
            if entry is None:
                text = self._input(args, data)
                path = args[0] if args else ""
            else:
                if entry.directory:
                    continue
                is_doc = "." + entry.name.rpartition(".")[2].lower() in office.EXTENSIONS
                raw = self._scan_file(entry, office.MAX_RAW if is_doc else MAX_FILE)
                if raw is None:
                    continue
                try:
                    text = office.extract(raw, entry.name).text if is_doc else self._decode(raw)
                except ValueError:
                    self.truncated = True
                    continue
                path = _path(entry)
            prefix = path + ":" if recursive else ""
            count = 0
            for i, row in enumerate(text.splitlines(), 1):
                if (term in (row.casefold() if "i" in flags else row)) == ("v" in flags):
                    continue
                count += 1
                if "l" in flags:
                    rows.append(path)
                    break
                if "c" not in flags:
                    line = prefix + (f"{i}:" if "n" in flags else "") + row
                    byte_count += len(line.encode()) + 1
                    require(
                        len(rows) < MAX_ROWS and byte_count <= 2 * MAX_FILE,
                        "Too many matches. Narrow your search.",
                    )
                    rows.append(line)
            if "c" in flags:
                rows.append(prefix + str(count))
        return rows

    def _document(self, verb, args):
        require(args)
        path = self._resolve(_parts(args.pop()))
        require(not path.directory and path.size <= office.MAX_RAW, "Use a document of up to 12 MiB.")
        if verb in ("zipinfo", "ziptext"):
            require(path.name.lower().endswith(".zip"), "Choose a ZIP file.")
            require(len(args) == int(verb == "ziptext"), "Use zipinfo FILE or ziptext NUMBER FILE.")
            return zip_rows(self.fs.read(path, limit=office.MAX_RAW), _number(args[0]) if args else None)
        if verb in ("pdfinfo", "pdftotext"):
            require(path.name.lower().endswith(".pdf"), "Choose a PDF file.")
            flags = {}
            while args:
                require(
                    verb == "pdftotext"
                    and len(args) >= 2
                    and args[0] in ("-f", "-l")
                    and args[0] not in flags,
                    "Use pdftotext [-f FIRST] [-l LAST] file.pdf.",
                )
                option = args.pop(0)
                flags[option] = _number(args.pop(0))
            rows, following, partial = pdf_rows(
                self.fs.read(path, limit=office.MAX_RAW),
                self._active,
                first=flags.get("-f", 1) if verb == "pdftotext" else None,
                last=flags.get("-l"),
            )
            self.truncated |= partial
            self.next_pdf = following
            return rows
        if verb == "xlsx":
            require(path.name.lower().endswith(".xlsx") and args, "Choose an XLSX workbook.")
        try:
            doc = office.extract(self.fs.read(path, limit=office.MAX_RAW), path.name)
        except ValueError:
            raise CommandError(office.UNAVAILABLE) from None
        if verb == "doc":
            require(not args)
            return doc.text.splitlines()
        action = args.pop(0)
        if action == "sheets":
            require(not args)
            return [
                f"{i} │ {json.dumps(item.name, ensure_ascii=False)}" for i, item in enumerate(doc.sheets, 1)
            ]
        require(action in ("columns", "count", "preview", "sum", "stats", "column") and args)
        index = _number(args.pop(0))
        require(index <= len(doc.sheets), "Use xlsx sheets to see the available sheet numbers.")
        field = None
        if action in ("sum", "stats", "column"):
            require(args)
            field = args.pop(0)
        require(not args)
        return table_rows(doc.sheets[index - 1].csv_text(), action, field)

    def _stage(self, verb, args, data):
        if verb == "help":
            require(not args)
            return HELP
        if verb == "pwd":
            require(not args)
            return [_path(self.root) + "/"]
        if verb == "cd":
            require(len(args) == 1, "Choose one visible folder. For the parent use UP.")
            entry = self._resolve(_parts(args[0]))
            require(entry.directory, "Choose a folder.")
            self.fs.check(entry)
            self.opened = entry
            return [_path(entry) + "/"]
        if verb == "echo":
            return [" ".join(args)]
        if verb in ("ls", "find", "du", "stat", "file"):
            return self._listing(verb, args)
        if verb in ("tree", "recent", "largest", "duplicates"):
            return self._overview(verb, args)
        if verb in ("diff", "cmp", "sha256sum"):
            return self._compare(verb, args)
        if verb in ("head", "tail"):
            count = _count_flag(args)
            rows = self._input(args, data).splitlines()
            return rows[:count] if verb == "head" else rows[-count:]
        if verb == "grep":
            return self._grep(args, data)
        if verb in ("doc", "xlsx", "pdfinfo", "pdftotext", "zipinfo", "ziptext"):
            return self._document(verb, args)
        if verb in ("csv", "tsv", "json"):
            require(args)
            action = args.pop(0)
            if verb == "json":
                require(action in ("pretty", "get", "keys", "length"))
                require(action != "get" or args)
                pointer = args.pop(0) if action == "get" else None
                return json_rows(self._input(args, data), action, pointer)
            require(action in ("columns", "count", "preview", "sum", "stats", "column"))
            field = None
            if action in ("sum", "stats", "column"):
                require(args)
                field = args.pop(0)
            return table_rows(self._input(args, data), action, field, tab=verb == "tsv")
        if verb == "cut":
            require(len(args) >= 4 and args[0] == "-d" and len(args[1]) == 1 and args[2] == "-f")
            column = _number(args[3]) - 1
            return [
                parts[column]
                for row in self._input(args[4:], data).splitlines()
                if len(parts := row.split(args[1])) > column
            ]
        flags = _flags(args, {"wc": "lwc", "sort": "nru", "uniq": "c", "cat": "n", "nl": ""}[verb])
        text = self._input(args, data)
        require(len(text) <= 2 * MAX_FILE)
        if verb == "wc":
            sizes = {"l": text.count("\n"), "w": len(text.split()), "c": len(text.encode())}
            return [" ".join(str(v) for k, v in sizes.items() if not flags or k in flags)]
        rows = text.splitlines()
        if verb == "nl" or (verb == "cat" and "n" in flags):
            return [f"{index}\t{line}" for index, line in enumerate(rows, 1)]
        if verb == "sort":
            rows.sort(key=_key if "n" in flags else None, reverse="r" in flags)
            return list(dict.fromkeys(rows)) if "u" in flags else rows
        if verb == "uniq":
            return [
                (str(sum(1 for _ in group)) + " " if "c" in flags else "") + line
                for line, group in groupby(rows)
            ]
        return rows

    def _report(self, text, dest, data, rows):
        parts = _parts(dest)
        require(parts and parts[-1].casefold().endswith((".txt", ".md")), "Save to a new .txt or .md file.")
        require(
            data.strip() and len(data.encode()) <= MAX_OUTPUT and len(rows) <= 240,
            "Preview needs 1–240 lines and up to 12000 bytes. Narrow the report.",
        )
        require(not self.truncated, "Partial results cannot be saved. Narrow the command.")
        parent, name = self._destination(dest)
        self._active()
        report = Report(parent, name, data, text, self.root)
        path = "/".join((*parent.parts, name))
        return [
            f"SAVE REPORT · PREVIEW ONLY · new file {path} · {report.total_bytes} bytes",
            "The complete UTF-8 output below ends with a newline. Existing files are never replaced.",
            data,
        ], report

    def report_name(self):
        """Pick a concrete preview destination now. A replay must never auto-rename it."""
        try:
            names = {e.name.casefold() for e in self._children(self.root)}
        except (ValueError, OSError):
            return None
        if self.truncated:
            return None
        for index in range(1, 101):
            name = "Report.txt" if index == 1 else f"Report ({index}).txt"
            if name.casefold() not in names:
                return name
        return None

    def run(self, text, *, page=0, expected=None):
        self.deadline = time.monotonic() + 4
        self.visited = {}
        self.opened = None
        self.scanned = self.read_count = self.read_bytes = 0
        self.truncated = False
        self.stamp = ""
        self.can_save = False
        self.next_pdf = None
        self.page_count = 1
        self._active()
        self.fs.check(self.root)
        stages = parse(text)
        if stages[0][0] in WRITE:
            return self._plan(stages[0][0], stages[0][1:])
        data = None
        rows = []
        for verb, *args in stages:
            self._active()
            if verb == "save":
                return self._report(text, args[0], data, rows)
            rows = self._stage(verb, args, data)
            require(len(rows) <= MAX_ROWS, "Too many rows. Narrow the input.")
            data = "\n".join(rows) + ("\n" if rows else "")
            require(len(data.encode()) <= 2 * MAX_FILE, "Pipeline output too large.")
        self._active()
        pages = list(_pages(rows)) or ["(empty)"]
        self.page_count = len(pages)
        self.stamp = hashlib.sha256(bytes([self.truncated]) + data.encode()).hexdigest()[:16]
        if expected is not None and expected != self.stamp:
            raise CommandError("Output changed. Run the command again from page one.")
        require(type(page) is int and 0 <= page < self.page_count, "Page unavailable.")
        partial = self.truncated or self.page_count > 1
        self.can_save = bool(
            not partial and data.strip() and len(data.encode()) <= MAX_OUTPUT and len(stages) < 6
        )
        coverage = (
            "COVERAGE PARTIAL · output or scan limit reached" if partial else "COVERAGE · visible items only"
        )
        if self.page_count > 1:
            coverage += f" · page {page + 1}/{self.page_count} · STATE {self.stamp}"
        return [coverage, pages[page]], None
