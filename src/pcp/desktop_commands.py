"""Link-composed operations within one authorized folder. Only execute() writes."""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from pcp.desktop_data import IMAGE_TYPES, TEXT_TYPES
from pcp.desktop_fs import Entry, SafeFS

PHOTOS = IMAGE_TYPES | {".heic", ".heif", ".avif", ".dng", ".raw"}
MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
MAX_ENTRIES = 2048
MAX_FOLDERS = 128
MAX_DEPTH = 16
SCAN_SECONDS = 2.5
COPY_SECONDS = 7.0
MAX_COPIES = 25
MAX_FILE = 32 * 1024**2
MAX_TOTAL = 128 * 1024**2
PAGE = 25
ORDERS = ("NAME", "SIZE", "EXTENSION", "DATE")


@dataclass(frozen=True, slots=True)
class Command:
    order: str = "NAME"
    kind: str = "ALL"
    recursive: bool = False
    group: str = ""
    limit: int = 0
    page: int = 0
    preview: bool = False
    expected: str = ""

    def __post_init__(self):
        if (
            self.order not in ORDERS
            or self.kind not in ("ALL", "PHOTOS", "TEXT")
            or self.group not in ("", "MONTH", "EXTENSION")
            or type(self.limit) is not int
            or self.limit not in (0, 3, 10, 25)
            or type(self.page) is not int
            or not 0 <= self.page <= MAX_ENTRIES // PAGE
            or type(self.recursive) is not bool
            or type(self.preview) is not bool
        ):
            raise ValueError("Invalid folder command.")


@dataclass(frozen=True, slots=True)
class CopyItem:
    source: Entry
    month: str
    folder: Entry | None


@dataclass(frozen=True, slots=True)
class CopyPlan:
    root: Entry
    recursive: bool
    items: tuple[CopyItem, ...]
    stamp: str

    @property
    def total_bytes(self):
        return sum(item.source.size for item in self.items)


@dataclass(frozen=True, slots=True)
class _File:
    entry: Entry
    modified: int
    date: str
    suffix: str

    @property
    def path(self):
        return "/".join(self.entry.parts)


@dataclass
class _Scan:
    root: Entry
    files: list[_File]
    children: dict[str, Entry]
    partial: bool
    stamp: str


def _check(live):
    if not live():
        raise ValueError("Folder access expired.")


def _quote(name):
    return json.dumps(name, ensure_ascii=False)


def _key(name):
    return unicodedata.normalize("NFC", name).casefold()


def _count(number, noun):
    return f"{number} {noun}" + ("" if number == 1 else "s")


def _results(cmd, scan):
    matches = [
        row
        for row in scan.files
        if cmd.kind == "ALL" or row.suffix in (PHOTOS if cmd.kind == "PHOTOS" else TEXT_TYPES)
    ]
    total = sum(row.entry.size for row in matches)
    lines = [
        f"FILTER {cmd.kind} · SORT {cmd.order} · " + ("TOP " + str(cmd.limit) if cmd.limit else "SHOW ALL"),
        f"COUNT {_count(len(matches), 'file')} · TOTAL {_count(total, 'byte')} across all matches",
    ]
    if cmd.group:
        groups = {}
        for row in matches:
            label = row.date[:7] if cmd.group == "MONTH" else row.suffix or "(no extension)"
            groups.setdefault(label, []).append(row)
        values = [
            (key, len(items), sum(row.entry.size for row in items), max(row.modified for row in items))
            for key, items in groups.items()
        ]
        index = {"SIZE": 2, "DATE": 3}.get(cmd.order)
        values.sort(key=lambda v: (-v[index] if index else 0, v[0]))
        lines.append(f"GROUP {cmd.group} · {_count(len(values), 'group')} │ Files │ Bytes")
        rows = [f"{_quote(key)} │ {count} │ {size}" for key, count, size, _ in values]
    else:

        def order(row):
            key = {
                "NAME": _key(row.entry.name),
                "EXTENSION": row.suffix,
                "DATE": -row.modified,
                "SIZE": -row.entry.size,
            }[cmd.order]
            return key, _key(row.path), row.path

        matches.sort(key=order)
        lines.append("Rank │ Relative path │ Bytes │ Modified UTC")
        rows = [f"{_quote(row.path)} │ {row.entry.size} │ {row.date}" for row in matches]
    count = min(cmd.limit or len(rows), len(rows))
    start = cmd.page * PAGE
    if start >= count and start:
        raise ValueError("Page unavailable.")
    lines.extend(f"{i} │ {text}" for i, text in enumerate(rows[start : min(count, start + PAGE)], start + 1))
    if not count:
        lines.append("No matching files in this scan.")
    displayed = (
        []
        if cmd.group
        else [
            (f"INSPECT {i} · {row.path}", row.entry)
            for i, row in enumerate(matches[start : min(count, start + PAGE)], start + 1)
        ]
    )
    return lines, count, displayed


def _controls(cmd, count, stamp):
    options = []

    def add(label, **settings):
        options.append((label, replace(cmd, **({"page": 0, "expected": ""} | settings))))

    if cmd.page:
        add("PREV", page=cmd.page - 1, expected=stamp)
    if (cmd.page + 1) * PAGE < count:
        add("NEXT", page=cmd.page + 1, expected=stamp)
    for name in ORDERS:
        add("SORT " + name, order=name)
    for n in (3, 10, 25):
        add(f"TOP {n}", limit=n)
    add("SHOW ALL", limit=0)
    add("THIS FOLDER" if cmd.recursive else "RECURSIVE", recursive=not cmd.recursive)
    add("FILTER PHOTOS", kind="PHOTOS")
    add("FILTER TEXT", kind="TEXT")
    add("ALL FILES", kind="ALL")
    add("GROUP MONTH", group="MONTH")
    add("GROUP EXTENSION", group="EXTENSION")
    add("LIST FILES", group="")
    if cmd.kind != "TEXT":
        add("COPY BY MONTH", preview=True, expected=stamp)
    return options


class FolderCommands:
    def __init__(self, fs: SafeFS):
        if set(fs.roots) != {"Folder"}:
            raise ValueError("Choose exactly one folder.")
        self.fs = fs

    def _scan(self, recursive, live):
        _check(live)
        end = time.monotonic() + SCAN_SECONDS
        root = self.fs.root("Folder")
        queue = deque([root])
        fingerprint = hashlib.sha256(root.version.encode())
        files = []
        children = {}
        partial = False
        remaining = MAX_ENTRIES
        for _ in range(MAX_FOLDERS):
            _check(live)
            if not queue or not remaining or time.monotonic() >= end:
                break
            folder = queue.popleft()
            try:
                entries, truncated = self.fs.children(folder, limit=remaining)
            except (ValueError, OSError):
                if folder == root:
                    raise
                partial = True
                continue
            partial |= truncated
            remaining -= len(entries)
            for entry in entries:
                _check(live)
                if time.monotonic() >= end:
                    partial = True
                    break
                if folder == root:
                    children[entry.name] = entry
                if entry.directory:
                    fingerprint.update(entry.version.encode())
                    if recursive:
                        if len(entry.parts) >= MAX_DEPTH:
                            partial = True
                        else:
                            queue.append(entry)
                    continue
                try:
                    ns = self.fs.modified(entry)
                    when = datetime.fromtimestamp(ns // 10**9, timezone.utc).isoformat()
                except (ValueError, OSError, OverflowError):
                    partial = True
                    continue
                fingerprint.update(entry.version.encode())
                suffix = "." + entry.name.rsplit(".", 1)[1].casefold() if "." in entry.name else ""
                files.append(_File(entry, ns, when.replace("+00:00", "Z"), suffix))
        _check(live)
        partial |= bool(queue)
        fingerprint.update(b"partial" if partial else b"complete")
        return _Scan(root, files, children, partial, fingerprint.hexdigest())

    def _plan(self, scan, recursive, live):
        if scan.partial:
            raise ValueError("A partial scan cannot be copied. Choose a smaller folder.")
        # Month trees are destinations, never sources, even on a later recursive scan.
        photos = [
            row for row in scan.files if row.suffix in PHOTOS and not MONTH.fullmatch(row.entry.parts[0])
        ]
        if not photos:
            raise ValueError("No photos outside the month folders.")
        if len(photos) > MAX_COPIES or sum(row.entry.size for row in photos) > MAX_TOTAL:
            raise ValueError("A copy can include up to 25 photos and 128 MiB total. Choose a smaller folder.")
        if any(row.entry.size > MAX_FILE for row in photos):
            raise ValueError("Each photo must fit in 32 MiB.")
        occupied = {}
        items = []
        remaining = MAX_ENTRIES
        for photo in photos:
            _check(live)
            month = photo.date[:7]
            folder = scan.children.get(month)
            if month not in occupied:
                existing = []
                if folder:
                    if not folder.directory:
                        raise ValueError("A month folder name is already in use by a file.")
                    try:
                        existing, more = self.fs.children(folder, limit=remaining)
                    except (ValueError, OSError):
                        raise ValueError("Cannot check the destination folder.") from None
                    remaining -= len(existing)
                    if more:
                        raise ValueError("Destination too large to check for conflicts.")
                occupied[month] = {_key(child.name) for child in existing}
            name = photo.entry.name
            if name != name.strip() or len(name.encode()) > 255:
                raise ValueError("A photo has an unsupported destination name.")
            if _key(name) in occupied[month]:
                raise ValueError(f"Name conflict in {month}. No existing file will be overwritten.")
            occupied[month].add(_key(name))
            items.append(CopyItem(photo.entry, month, folder))
        return CopyPlan(scan.root, recursive, tuple(items), scan.stamp)

    def view(self, command: Command, live, *, inspect=False):
        scan = self._scan(command.recursive, live)
        scope = "RECURSIVE" if command.recursive else "THIS FOLDER"
        lines = [
            f"FOLDER · {scope} · STATE {scan.stamp[:16]}",
            "COVERAGE PARTIAL · Some items could not be checked."
            if scan.partial
            else "COVERAGE COMPLETE within visible scope",
        ]
        back = replace(command, page=0, expected="", preview=False)
        if command.expected and command.expected != scan.stamp:
            return [*lines, "Folder changed. Reopen the list."], [("BACK TO LIST", back)], None
        if command.preview:
            options = [("BACK TO LIST", back)]
            lines += [
                "COPY BY MONTH · PREVIEW ONLY · Nothing has been copied.",
                "All photos by extension in this scope, regardless of TOP. Existing month trees are excluded.",
                "Destinations use the modified date in UTC. Originals stay in place. Copies never overwrite files.",
            ]
            if command.kind == "TEXT":
                return [*lines, "Select FILTER PHOTOS first."], options, None
            try:
                plan = self._plan(scan, command.recursive, live)
            except ValueError as exc:
                _check(live)
                return [*lines, str(exc)], options, None
            lines.append(
                f"{_count(len(plan.items), 'photo')} · {_count(plan.total_bytes, 'byte')} · Source → destination"
            )
            for item in plan.items:
                original = "/".join(item.source.parts)
                dest = item.month + "/" + item.source.name
                lines.append(f"{_quote(original)} → {_quote(dest)} · {_count(item.source.size, 'byte')}")
            _check(live)
            return lines, options, plan
        details, count, displayed = _results(command, scan)
        lines += [
            "SORT SIZE shows largest first. SORT DATE shows newest first. Choose TOP 3, TOP 10 or TOP 25.",
            "Filters use extensions. GROUP MONTH uses the modified date in UTC.",
        ]
        if command.kind != "TEXT":
            lines.append("COPY BY MONTH previews all photos in scope. TOP affects only the displayed list.")
        _check(live)
        controls = _controls(command, count, scan.stamp)
        if inspect:
            controls.extend(displayed)
        return [*lines, *details], controls, None

    def execute(self, plan: CopyPlan, live):
        """The caller authorizes this exact preview and handles nonce replay."""
        if type(plan) is not CopyPlan:
            raise ValueError("Invalid copy plan.")
        end = time.monotonic() + COPY_SECONDS

        def active():
            return live() and time.monotonic() < end

        scan = self._scan(plan.recursive, active)
        if self._plan(scan, plan.recursive, active) != plan:
            raise ValueError("Folder changed. Preview the copy again.")
        created = {}
        verified = 0
        try:
            for item in plan.items:
                _check(active)
                self.fs.check(item.source)
                folder = item.folder or created.get(item.month)
                if not folder:
                    _check(active)
                    folder = created[item.month] = self.fs.mkdir(plan.root, item.month)
                _check(active)
                copy = self.fs.copy(item.source, folder, name=item.source.name, live=active)
                self.fs.check(copy)
                verified += 1
            _check(active)
        except (ValueError, OSError):
            raise ValueError(
                f"Copy incomplete. {verified} of {len(plan.items)} verified. "
                "Check the destination folders before retrying."
            ) from None
        folders = len({item.month for item in plan.items})
        return (
            f"Copied {_count(verified, 'photo')} ({_count(plan.total_bytes, 'byte')}) into "
            f"{_count(folders, 'month folder')}. Originals unchanged."
        )
