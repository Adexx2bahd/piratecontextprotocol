"""Local owner process for PCP Desktop. Commands come exclusively from the parent application's pipe."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import socket
import ssl
import sys
import time
from collections import OrderedDict
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import certifi
import uvicorn
from starlette.requests import Request
from starlette.responses import Response
from websockets.asyncio.client import connect

from pcp.config import Settings
from pcp.desktop_computer import Computer, Diagnostics
from pcp.desktop_data import DesktopData
from pcp.desktop_fs import SafeFS, local_roots, scoped_folder
from pcp.desktop_guidance import handoff
from pcp.desktop_memory import MemoryBrowser
from pcp.desktop_projects import Projects
from pcp.desktop_relay import (
    CONNECT,
    MAX_ACTIVE_PER_SHARE,
    MAX_ADDRESS,
    MEMORY_PROTOCOL,
    NODE,
    NOTE_CONNECT,
    NOTE_PREFIX,
    PREFIX,
    PROTOCOL,
    SEARCH_PROTOCOL,
    SESSION_CONNECT,
    SESSION_PREFIX,
    TERMINAL_PROTOCOL,
    WRITER_EXTENSION,
    _binary,
    desktop_headers,
    guard,
    preview,
    render,
    search_request,
    writer_request,
)
from pcp.desktop_relevance import MemoryIndex
from pcp.desktop_review import MAX_PROGRAM, WriterLinks
from pcp.desktop_screen import close_sources, screens, windows
from pcp.desktop_shell import FolderTerminal
from pcp.desktop_window_mac import CaptureBridge, Picker
from pcp.desktop_write import SessionWriter
from pcp.identifiers import (
    generate_cap,
    generate_nonce,
    generate_seed,
    hash_cap,
    is_valid_cap,
    is_valid_nonce,
)
from pcp.link import origin, unpack
from pcp.negotiate import negotiate_media_type

DEFAULT_RELAY = "https://pcp.cx"
RELAY_TERMS_VERSION = "2026-12-28.1"
MAX_NOTE_FRAME = 128 * 1024


def _draft(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Paste the note or the chat’s JSON reply first.")
    value = raw.strip()
    if value.startswith("```"):
        block = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", value, re.DOTALL | re.I)
        if not block:
            raise ValueError("Paste one complete note.")
        value = block[1]
    if value.startswith(("{", "[")) or value == "null":
        try:
            obj = unpack(value, MAX_NOTE_FRAME)
            if set(obj) != {"note"}:
                raise ValueError
            value = obj["note"]
        except (ValueError, TypeError, RecursionError):
            raise ValueError('Expected a single JSON object with only a "note" field.') from None
    return DesktopData._text(value)


class DirectConnection(connect):
    # The user selected this relay. Do not silently transfer their grant to another origin.
    def process_redirect(self, exc):
        return exc


def _relay(value):
    if value == "local":
        return value
    try:
        if not isinstance(value, str) or not value.strip() or len(value) > 255:
            raise ValueError
        address = origin(value.strip())
        url = urlsplit(address)
        if url.hostname.rstrip(".") == "pcp.cx" and url.port in (None, 443):
            return DEFAULT_RELAY
        return address
    except ValueError:
        raise ValueError("Enter an HTTPS origin without a path.") from None


def _ids(values):
    if (
        not isinstance(values, list)
        or not all(isinstance(v, str) for v in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("Invalid selection.")
    return values


def _page(lines, links):
    return {"lines": lines, "links": links}


class Share:
    """One immutable selection. Neither the relay nor a browser can select new sources."""

    def __init__(
        self,
        data,
        memories,
        entries,
        screen,
        ttl,
        *,
        allow_note=False,
        kind="display",
        computer=None,
        terminal=None,
        project_name=None,
        personal_memory=False,
        collaborate=False,
        write=False,
        originals=False,
        uploads=False,
        memory_info=None,
    ):
        if computer and (allow_note or entries or memories or screen or ttl > 300):
            raise ValueError("Share computer access separately.")
        self.folder = isinstance(terminal, FolderTerminal)
        if terminal and (
            computer
            or allow_note
            or (write and not self.folder)
            or entries
            or memories
            or screen
            or ttl != 300
            or project_name
        ):
            raise ValueError("Share diagnostics separately with read-only access.")
        self.computer = computer
        self.terminal = terminal
        self.project_name = project_name
        if type(collaborate) is not bool or (
            collaborate and (not write or computer or terminal or allow_note)
        ):
            raise ValueError("Collaboration needs an ordinary share with Allow write.")
        self.collaborate = collaborate
        self.personal_memory = personal_memory
        self.computer_lock = asyncio.Lock()
        self.listing_slots = asyncio.Semaphore(MAX_ACTIVE_PER_SHARE)
        self.reply_lock = asyncio.Lock()
        self.data = data
        self.sample_code = None
        # Local window recovery only. Never include these IDs in public pages.
        self.selection_ids = None
        self.memories = memories
        self.memory = MemoryBrowser(memories, memory_info) if memories or collaborate else None
        self.entries = entries
        self.originals = originals
        self.uploads = uploads
        self.screen = screen
        self.kind = kind
        self.write = write
        self.v2 = (
            write
            or computer is not None
            or terminal is not None
            or bool(screen and screen.live and not allow_note)
        )
        self.frames = OrderedDict()
        self.last_digest = None
        self.writer = (
            terminal.writer
            if self.folder
            else SessionWriter(
                data, memories, computer, self.live, collaborate=collaborate, memory_info=memory_info
            )
            if write
            else data.open_note_writer(ttl)
            if allow_note
            else None
        )
        # A writer-only memory browser owns separate handles so an editor
        # may retrieve newly saved records without widening the reader grant.
        self.editor_memory = (
            MemoryBrowser(self.writer.editor_notes, memory_info)
            if self.write and not (self.terminal or self.computer or self.collaborate)
            else self.memory
        )
        self.menu_key = secrets.token_bytes(32)
        self.writer_links = WriterLinks(extended=not self.folder) if self.write else None
        self.review = None
        self.saved = None
        self.attempted = False
        self.unverified = False
        self.save_lock = asyncio.Lock()
        self.screen_lock = asyncio.Lock()
        self.cap = generate_cap()
        self.url = ""
        self.ttl = ttl
        self.deadline = time.monotonic() + ttl
        self.expires = time.time() + ttl
        self.granted = {"root"}
        self.closed = False
        self.reads = 0
        self.task = None
        self.ws = None

    @classmethod
    def fjord_sample(cls):
        """Create two records in memory without opening the user's note or file store."""
        code = "FJ-" + secrets.token_hex(4).upper()
        share = cls(
            None,
            {
                "1": "The original budget proposal for Project Fjord was €470. It was rejected.",
                "2": f"Final decision for Project Fjord. The approved spending limit is €437. Approval code {code}.",
            },
            [],
            None,
            300,
            project_name="Project Fjord · fictional sample",
            memory_info={"1": {"kind": "note"}, "2": {"kind": "decision"}},
        )
        share.sample_code = code
        return share

    def live(self):
        return not self.closed and time.monotonic() < self.deadline and time.time() < self.expires

    def prompt(self):
        return handoff(self)

    def review_note(self, raw):
        if (
            self.data is None
            or self.terminal
            or (self.computer and not self.write)
            or not self.live()
            or self.attempted
        ):
            raise ValueError("Start a new share to save another note.")
        self.review = None
        self.review = {"note": _draft(raw), "review_id": generate_nonce() if self.write else generate_cap()}
        return dict(self.review)

    async def execute(self, key, nonce, program):
        async with self.save_lock:
            if (
                not self.live()
                or not self.writer
                or not isinstance(key, str)
                or not is_valid_cap(key)
                or not secrets.compare_digest(key, self.writer.cap)
            ):
                return None
            result = await self._execute(nonce, program)
            # Only direct, verified creations originate at a link. Owner-reviewed drafts
            # call _execute separately. Optional local metadata must not change a receipt.
            if result["status"] == 200 and result["code"] == "NOTE_CREATED" and self.data:
                with suppress(ValueError, OSError):
                    await asyncio.to_thread(self.data.mark_link_note, result["id"])
            return result

    async def _execute(self, nonce, program):
        # The same grant, nonce, transaction and receipt apply to direct writes and owner-approved drafts.
        writer = self.writer
        if self.folder:
            return await asyncio.to_thread(writer.apply, nonce, program, self.live)
        if program is None:
            result = await asyncio.to_thread(writer.receipt, nonce)
        else:
            result = await asyncio.to_thread(writer.execute, nonce, program)
        if self.write:
            self.saved = self.writer.saved
            # Every uncertain multi-write stays unverified for this grant.
            # An unrelated success or lookup cannot clear a previous warning.
            self.unverified |= result["status"] == 503
            key = result.get("id")
            if (
                self.editor_memory
                and key in self.editor_memory.notes
                and result["code"] in ("NOTE_CREATED", "NOTE_UPDATED")
            ):
                # Invalidate the selected-only index even if a metadata read fails.
                info = {}
                with suppress(ValueError, OSError):
                    rows = await asyncio.to_thread(self.data.memory_records, only=int(key))
                    if rows and rows[0]["text"] == self.editor_memory.notes[key]:
                        info = rows[0]
                self.editor_memory.update(key, info)
                if self.memory and self.memory is not self.editor_memory and key in self.memories:
                    self.memory.update(key, info)
        elif result["status"] == 200 and result["id"]:
            self.saved = {"id": result["id"], "note": result["note"]}
            self.attempted = True
            self.unverified = False
        elif result["status"] == 503 and not self.saved:
            self.attempted = self.unverified = True
        return result

    async def confirm(self, review_id):
        async with self.save_lock:
            if (
                self.data is None
                or self.terminal
                or (self.computer and not self.write)
                or not self.live()
                or not self.review
                or self.review["review_id"] != review_id
            ):
                raise ValueError("Review the current note first.")
            text = self.review["note"]
            if self.write:
                result = await self._execute(self.review["review_id"], "note/add/" + quote(text, safe=""))
                if result["status"] != 200:
                    raise ValueError("Note not verified. Check Agent Memory.")
                return {"id": result["id"], "note": result["note"]}
            if self.saved and self.saved["note"] == text:
                return dict(self.saved)
            if self.attempted:
                raise ValueError("Check Agent Memory before starting a new share.")
            if self.writer:
                result = await self._execute(self.writer.nonce, "note/add/" + quote(text, safe=""))
                if result["status"] != 200 or not self.saved:
                    raise ValueError("Note not verified. Check Agent Memory and start a fresh share.")
            else:
                self.attempted = True
                try:
                    nid = await asyncio.to_thread(self.data.add_memory, text)
                    rows = await asyncio.to_thread(self.data.memories)
                    if not any(row["id"] == nid and row["text"] == text for row in rows):
                        raise ValueError
                except (OSError, ValueError):
                    self.unverified = True
                    raise ValueError("Not verified. Check Agent Memory before retrying.") from None
                self.saved = {"id": nid, "note": text}
            return dict(self.saved)

    def public(self):
        return {
            **({"sample": True, "sample_code": self.sample_code} if self.sample_code else {}),
            **({"folder": True} if self.folder else {}),
            **({"collaborate": True, "sharedNotes": len(self.memories)} if self.collaborate else {}),
            **({"personalMemory": True} if self.personal_memory else {}),
            **({"computer": True, "activity": list(self.computer.activity)} if self.computer else {}),
            **({"terminal": True, "activity": list(self.terminal.activity)} if self.terminal else {}),
            "url": self.url,
            "prompt": self.prompt(),
            "allow_note": bool(self.writer and not self.write),
            "write": self.write,
            **({"writes": self.writer.state, "activity": list(self.writer.activity)} if self.write else {}),
            "saved": self.saved,
            "unverified": self.unverified,
            "expires": int(self.expires),
            "reads": self.reads,
            "liveScreen": bool(self.screen and self.screen.live),
        }

    async def read(self, node, *, search=None, editor=False):
        # A writer must never receive the target of a version newer than the displayed data.
        if self.write:
            async with self.save_lock:
                return await self._read(node, search, editor)
        return await self._read(node, search, editor)

    async def _read(self, node, search, editor):
        if not self.live() or node not in self.granted:
            raise ValueError
        target_node = node
        browser = self.editor_memory if editor else self.memory
        if self.computer or self.terminal:
            source = self.terminal or self.computer
            # A single slow permission prompt, filesystem provider or disk
            # must not hold up unrelated directory listings. Scans, file
            # decoders, terminal commands and writer targets remain serial.
            listing = self.computer and not self.write and not search and source.listing(node)
            async with self.listing_slots if listing else self.computer_lock:
                if not self.live():
                    raise ValueError
                if self.folder:
                    page = await asyncio.to_thread(source.view, node, self.live, search, editor=editor)
                else:
                    page = await asyncio.to_thread(source.view, node, self.live, search)
        elif browser and (search is not None or node == "mem_list_0" or node.startswith("nav_")):
            page, key = await asyncio.to_thread(browser.read, node, search)
            if key:
                target_node = "mem_" + key
        elif search is not None:
            raise ValueError
        elif node == "root":
            lines = ["PCP · Private selection"]
            if self.personal_memory:
                lines.extend(
                    [
                        f"PERSONAL MEMORY · STATE v{self.writer.state}",
                        "All active personal memories, including verified saves. Projects and archives are private.",
                    ]
                )
            elif self.collaborate:
                lines.extend(
                    [
                        f"COLLABORATION · STATE v{self.writer.state}",
                        "Shared notes include new notes from this session. Use REFRESH to check for changes.",
                    ]
                )
            if self.project_name:
                lines.append("PROJECT · " + self.project_name)
            if not (self.entries or self.screen or (browser and browser.notes)):
                lines.append("No existing items are shared.")
            links = []
            if self.screen and self.screen.live:
                # Issue a pair of unique device handles per entry. A check never captures a frame.
                token = generate_seed()
                self.frames[token] = None
                if len(self.frames) > 256:
                    old, _ = self.frames.popitem(last=False)
                    self.granted.difference_update(("frame_" + old, "check_" + old))
                source = "selected window only" if self.kind == "window" else "selected display"
                lines.append(f"LIVE SCREEN · {source} · frame {token[:8]}")
                links.extend(
                    [
                        {"label": "SCREEN NOW · " + source, "node": "frame_" + token},
                        {"label": "FRAME CHECK · capture status", "node": "check_" + token},
                    ]
                )
            elif self.screen:
                links.append({"label": "SCREEN · fixed image", "node": "screen"})
            if browser and browser.notes:
                if browser is not self.memory and len(browser.notes) > len(self.memories):
                    lines.append(
                        "EDITOR VIEW · Includes notes added by this writer. New notes are private to the editor link."
                    )
                details, actions = await asyncio.to_thread(browser.entry)
                lines.extend(details)
                links.extend(actions)
            if self.entries:
                scope = []
                if self.originals:
                    scope.append("selected originals")
                if self.uploads:
                    scope.append("fixed upload copies")
                label = " and ".join(scope) or "selected files"
                links.append({"label": "FILES · " + label, "node": "files"})
            page = _page(lines, links)
        elif node == "files":
            page = _page(["Files · selected entries"], self.entries)
        elif node.startswith("check_") and self.screen and self.screen.live:
            token = node[6:]
            check = self.frames[token]
            page = _page(
                [
                    f"FRAME CHECK · {token[:8]}",
                    check or "No capture verified for this frame. Open SCREEN NOW from the matching entry.",
                    "For a new observation, open NEXT FRAME and use the new SCREEN NOW link.",
                ],
                [],
            )
        elif (node == "screen" or node.startswith("frame_")) and self.screen:
            async with self.screen_lock:
                if not self.live():
                    raise ValueError
                token = node[6:]
                if self.screen.live:
                    if token not in self.frames:
                        raise ValueError
                    self.frames[token] = None
                page = await self.screen.read()
                if self.screen.live:
                    if not self.live() or token not in self.frames:
                        raise ValueError
                    digest = hashlib.sha256(page["data"].encode("ascii")).digest()
                    change = (
                        "First capture"
                        if self.last_digest is None
                        else (
                            "Same image bytes as the previous capture"
                            if digest == self.last_digest
                            else "Image bytes changed"
                        )
                    )
                    self.last_digest = digest
                    at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                    self.frames[token] = f"CAPTURED_AT {at} · {change}"
        elif self.data is not None:
            page = await asyncio.to_thread(self.data.view, node)
        else:
            raise ValueError
        if not self.live():
            raise ValueError
        if self.write and not self.folder and not search and "lines" in page:
            target = await asyncio.to_thread(self.writer.target, target_node)
            if target:
                page["target"] = target
        self.granted.update(item["node"] for item in page.get("links", []))
        self.reads += 1
        return page

    async def connect(self, relay):
        tls = None
        if relay.startswith("https:"):
            tls = ssl.create_default_context(cafile=certifi.where())
        protocols = [SEARCH_PROTOCOL, PROTOCOL] if self.computer else [PROTOCOL]
        if self.editor_memory and (self.v2 or not self.writer):
            protocols = [MEMORY_PROTOCOL, PROTOCOL]
        if self.folder:
            protocols = [TERMINAL_PROTOCOL, PROTOCOL]
        if self.write and not self.folder:
            protocols.append(WRITER_EXTENSION)
        self.ws = await DirectConnection(
            "ws" + relay[4:] + (SESSION_CONNECT if self.v2 else NOTE_CONNECT if self.writer else CONNECT),
            subprotocols=protocols,
            ssl=tls,
            proxy=None,
            compression=None,
            open_timeout=7,
            close_timeout=2,
            max_size=65536 if self.write and not self.folder else 4096,
            ping_interval=10,
            ping_timeout=10,
        )
        if self.ws.subprotocol not in protocols or (self.folder and self.ws.subprotocol != TERMINAL_PROTOCOL):
            raise ValueError
        if self.computer:
            self.computer.direct = self.ws.subprotocol == SEARCH_PROTOCOL
        for browser in (self.memory, self.editor_memory):
            if browser:
                browser.direct = self.ws.subprotocol == MEMORY_PROTOCOL
        greeting = dict(t="open", ttl=self.ttl)
        if self.write:
            greeting["verifier"] = hash_cap(self.writer.cap)
        elif self.writer:
            greeting.update(
                verifier=hash_cap(self.writer.cap), nonce=self.writer.nonce, state=self.writer.state
            )
        await self.ws.send(json.dumps(greeting))
        reply = unpack(await asyncio.wait_for(self.ws.recv(), 5), 4096)
        if self.writer_links:
            self.writer_links.extended = not self.folder and reply.get("receipts") == 1
        if (
            reply.get("t") != "ready"
            or reply.get("ttl") != self.ttl
            or (self.v2 and reply.get("transport") != "pcp-session")
            or (not self.v2 and self.writer and reply.get("transport") != "pcp-get")
            or not isinstance(reply.get("cap"), str)
            or not is_valid_cap(reply["cap"])
        ):
            raise ValueError
        self.url = (
            relay
            + (SESSION_PREFIX if self.v2 else NOTE_PREFIX if self.writer else PREFIX)
            + "/"
            + reply["cap"]
        )

    async def answer(self):
        await self._answer(await self.ws.recv())

    async def serve_computer_reads(self):
        """One socket reader, bounded concurrent GETs, replies correlated by id."""
        if not self.computer or self.writer:
            raise ValueError
        slots = asyncio.Semaphore(MAX_ACTIVE_PER_SHARE)

        async def answer_one(frame):
            try:
                await self._answer(frame)
            finally:
                slots.release()

        async with asyncio.TaskGroup() as group:
            while self.live():
                await slots.acquire()
                frame = await self.ws.recv()
                group.create_task(answer_one(frame))

    async def _answer(self, frame):
        advanced = bool(self.writer_links and self.writer_links.extended)
        msg = unpack(frame, 65536 if advanced else 4096)
        if (
            msg.get("t") == "pcp"
            and set(msg) == {"t", "id", "key", "nonce", "program"}
            and NODE.fullmatch(msg["id"])
            and self.writer
            and (
                msg["program"] is None
                or (
                    isinstance(msg["program"], str)
                    and len(msg["program"]) <= (MAX_PROGRAM if advanced else MAX_ADDRESS)
                    and msg["program"].isascii()
                )
            )
        ):
            result = await self.execute(msg["key"], msg["nonce"], msg["program"])
            if not result:
                raise ValueError
            if not advanced and "evidence" in result:
                # Older relays enforce the original exact proof schema.
                result = {k: v for k, v in result.items() if k != "evidence"}
            await self.ws.send(json.dumps({"id": msg["id"], "result": result}))
            return
        # Only a proven writer may reserve executable previews in the bounded plan cache.
        editor = False
        if (self.folder or advanced) and "key" in msg:
            key = msg.pop("key")
            if (
                not self.writer
                or not isinstance(key, str)
                or not is_valid_cap(key)
                or not secrets.compare_digest(key, self.writer.cap)
            ):
                raise ValueError
            editor = True
        search = None
        if (
            (
                (self.computer and self.computer.direct and msg.get("t") == "search")
                or (self.folder and msg.get("t") == "terminal")
                or (self.editor_memory and self.editor_memory.direct and msg.get("t") == "memory")
            )
            and set(msg) == {"t", "id", "nonce", "program"}
            and isinstance(msg["nonce"], str)
            and is_valid_nonce(msg["nonce"])
            and isinstance(msg["program"], str)
            and msg["program"].isascii()
            and len(msg["program"]) <= (1600 if self.folder else 400)
            and NODE.fullmatch(msg["id"])
        ):
            search = (msg["nonce"], msg["program"])
        elif (
            set(msg) != {"t", "node", "id"}
            or msg["t"] != "read"
            or not NODE.fullmatch(msg["node"])
            or not NODE.fullmatch(msg["id"])
        ):
            raise ValueError
        try:
            result = await self.read("root" if search else msg["node"], search=search, editor=editor)
        except (KeyError, ValueError, OSError):
            result = {"error": "unavailable"}
        async with self.reply_lock:
            if self.live():
                await self.ws.send(
                    json.dumps({"id": msg["id"], **result}, ensure_ascii=False, separators=(",", ":"))
                )

    async def disconnect(self):
        self.closed = True
        if self.writer_links:
            self.writer_links.close()
        if self.screen:
            await close_sources([self.screen])
        if self.writer:
            await asyncio.to_thread(self.writer.close)
        if self.ws:
            with suppress(Exception):
                await self.ws.send('{"t":"stop"}')
            with suppress(Exception):
                await self.ws.close()


class Desktop:
    def __init__(self, home):
        self.personal = DesktopData(home)
        self.projects = Projects(home, self.personal)
        self.safety_acknowledged = self.personal.safety_notice()
        self.relay_accepted = self.personal.relay_terms(RELAY_TERMS_VERSION)
        self.settings = Settings(db_path=home / "desktop.db")
        self.pref = home / "relay.txt"
        self.relay = _relay(self.pref.read_text().strip()) if self.pref.exists() else DEFAULT_RELAY
        self.files = {}
        self.screens = {}
        self.capture_bridge = None
        self.capture_kind = "display"
        self.selected_screen = None
        self.reviewed_fs = None
        self.share = None
        self.local_url = None
        self.ended = ""

    @property
    def data(self):
        return self.projects.active

    async def _change_project(self, action, p):
        previous = self.data
        if action == "create_project":
            result = await asyncio.to_thread(self.projects.create, p["name"])
        else:
            result = await asyncio.to_thread(self.projects.select, p["id"])
        # Note numbers are local to the selected store. No pending selection may cross stores.
        if self.files:
            await asyncio.to_thread(previous.forget_files, list(self.files))
        self.files.clear()
        await self.stop()
        return result

    async def command(self, action, p):
        if action == "accept_relay_terms":
            if (
                self.share
                or not self.safety_acknowledged
                or self.relay != DEFAULT_RELAY
                or set(p) != {"accepted", "version"}
                or p["accepted"] is not True
                or p["version"] != RELAY_TERMS_VERSION
            ):
                raise ValueError("Review the current PCP Relay Terms first.")
            self.relay_accepted = await asyncio.to_thread(
                self.personal.relay_terms, RELAY_TERMS_VERSION, accept=True
            )
            return self.relay_accepted
        if action == "acknowledge_safety":
            if (
                set(p) != {"accepted", "version"}
                or p["accepted"] is not True
                or not p["version"]
                or self.share
            ):
                raise ValueError("Acknowledge the notice before starting a share.")
            self.safety_acknowledged = await asyncio.to_thread(
                self.personal.safety_notice, version=p["version"]
            )
            return self.safety_acknowledged
        if action == "capture_status" and not p:
            # Private packaging check. It never presents a picker or requests a frame.
            if self.capture_bridge:
                await self.capture_bridge.request(self.capture_bridge.new_id(), "ping")
            return {"bridge": self.capture_bridge is not None}
        if action == "stop":
            await self.stop()
            return True
        if action == "state":
            if self.share and not self.share.live():
                await self.stop()
            state = {
                "safety_acknowledged": self.safety_acknowledged,
                "relay_terms_version": RELAY_TERMS_VERSION,
                "relay_terms_accepted": self.relay_accepted,
                "session": self.share.public() if self.share else None,
                "ended": self.ended,
                "relay": self.relay,
                "project": await asyncio.to_thread(lambda: self.projects.current),
            }
            if not p.get("brief"):
                if self.share and self.share.selection_ids is not None:
                    state["live_selection"] = {
                        **self.share.selection_ids,
                        "ttl": self.share.ttl,
                        "capture": self.share.kind if self.share.screen else None,
                    }
                active = await asyncio.to_thread(self.data.memory_records)
                archive = await asyncio.to_thread(self.data.memory_records, archived=True)
                state.update(
                    projects=await asyncio.to_thread(self.projects.list),
                    memories=[{"id": r["id"], "text": r["text"]} for r in active],
                    memory_info={
                        r["id"]: {k: v for k, v in r.items() if k not in ("id", "text")} for r in active
                    },
                    archived_memories=archive,
                    uploads=await asyncio.to_thread(self.data.uploads),
                    files=list(self.files.values()),
                )
            return state
        if action in ("review_note", "save_note"):
            session = self.share
            if (
                not session
                or session.terminal
                or (session.computer and not session.write)
                or not session.live()
            ):
                raise ValueError("No active share. Use New note to save a private note.")
            if action == "review_note":
                return session.review_note(p["draft"])
            if set(p) != {"review_id"} or not isinstance(p["review_id"], str):
                raise ValueError("Review the note first.")
            return await session.confirm(p["review_id"])
        if self.share:
            raise ValueError("Stop your current share first.")
        if action in ("create_project", "select_project"):
            return await self._change_project(action, p)
        if action == "rename_project":
            return await asyncio.to_thread(self.projects.rename, p["id"], p["name"])
        if action == "project_drop":
            current = self.projects.current
            if not current or set(p) != {"paths", "project_id"} or p["project_id"] != current["id"]:
                raise ValueError("Open the destination project and drop the files again.")
            return await asyncio.to_thread(self.data.import_uploads, p["paths"])
        if action == "computer_info":
            if p:
                raise ValueError("Computer access uses local drives only.")
            self.reviewed_fs = None
            fs = self.reviewed_fs = await asyncio.to_thread(self._filesystem)
            return {"roots": list(fs.roots), "excluded": fs.excluded}
        if action == "set_relay":
            relay = _relay(p["relay"])
            self.pref.write_text(relay, encoding="utf-8")
            self.relay = relay
            return relay
        if action in ("organize_memory", "memory_history", "restore_memory", "find_memories") or (
            action in ("add_memory", "update_memory", "remove_memory") and "project_id" in p
        ):
            current = self.projects.current
            if "project_id" not in p or p["project_id"] != (current["id"] if current else None):
                raise ValueError("Reopen the active project and try again.")
        if action == "memory_history":
            return await asyncio.to_thread(self.data.memory_history, p["id"])
        if action == "find_memories":
            query = p.get("query")
            anchor = p.get("anchor")
            if "anchor" in p:
                if not isinstance(anchor, str) or "query" in p:
                    raise ValueError("Choose one active note as your starting point.")
            elif (
                not isinstance(query, str)
                or not query.strip()
                or not query.isprintable()
                or len(query.encode()) > 512
            ):
                raise ValueError("Enter up to 512 bytes of search text.")

            def search_active():
                metadata = {r["id"]: r for r in self.data.memory_records()}
                if anchor is not None and anchor not in metadata:
                    raise ValueError("That note is no longer available.")
                index = MemoryIndex({key: r["text"] for key, r in metadata.items()}, metadata=metadata)
                matches = (
                    index.recommend(path=(anchor,), limit=25) if anchor is not None else index.search(query)
                )
                return [{"id": row.key, "reason": row.reason, "snippet": row.snippet} for row in matches]

            return await asyncio.to_thread(search_active)
        if action == "add_memory":
            return await asyncio.to_thread(
                self.data.add_memory, p["text"], kind=p.get("kind", "note"), pinned=p.get("pinned", False)
            )
        if action == "organize_memory":
            await asyncio.to_thread(
                self.data.organize_memory,
                p["id"],
                kind=p["kind"],
                pinned=p["pinned"],
                archived=p["archived"],
                revision=p["revision"],
            )
        elif action == "restore_memory":
            await asyncio.to_thread(self.data.restore_memory, p["id"], p["version"], p["revision"])
        elif action == "update_memory":
            await asyncio.to_thread(
                self.data.update_memory,
                p["id"],
                p["text"],
                revision=p.get("revision"),
                kind=p.get("kind"),
                pinned=p.get("pinned"),
            )
        elif action == "remove_memory":
            await asyncio.to_thread(self.data.remove_memory, p["id"])
        elif action == "add_uploads":
            return await asyncio.to_thread(self.data.import_uploads, p["paths"])
        elif action == "remove_upload":
            await asyncio.to_thread(self.data.remove_upload, p["id"])
        elif action == "select_files":
            added = await asyncio.to_thread(self.data.select_files, p["paths"], include_existing=True)
            self.files.update((item["id"], item) for item in added)
            return added
        elif action == "forget_files":
            ids = _ids(p["ids"])
            await asyncio.to_thread(self.data.forget_files, ids)
            for key in ids:
                self.files.pop(key, None)
        elif action == "screens":
            self.selected_screen = None
            await close_sources(self.screens.values())
            self.screens.clear()
            self.capture_kind = p.get("kind", "display")
            if self.capture_kind not in ("window", "display"):
                raise ValueError("Choose a window or display.")
            sources = await windows() if self.capture_kind == "window" else await screens()
            for source in sources:
                if isinstance(source, Picker):
                    source.bridge = self.capture_bridge
            self.screens = {generate_cap(): screen for screen in sources}
            return [
                dict(
                    id=key,
                    label=screen.label,
                    live=screen.live,
                    kind=self.capture_kind,
                    **({"picker": True} if getattr(screen, "picker", False) else {}),
                )
                for key, screen in self.screens.items()
            ]
        elif action == "screen_preview":
            self.selected_screen = None
            if p.get("id") is None:
                await close_sources(self.screens.values())
                self.screens.clear()
                return True
            screen = self.screens[p["id"]]
            await close_sources(other for other in self.screens.values() if other is not screen)
            url = await screen.preview()
            self.selected_screen = p["id"]
            return {"image": url, "live": screen.live, "label": screen.label, "kind": self.capture_kind}
        elif action in ("start", "preview"):
            return await self.prepare(p, action == "start")
        else:
            raise ValueError("Unknown action.")
        return True

    def _filesystem(self):
        fs = SafeFS(local_roots(), self.pref.parent)
        if not fs.roots:
            raise ValueError("No accessible local drives. Check file permissions.")
        return fs

    async def prepare(self, p, publish):
        if "sample" in p:
            if (
                not publish
                or set(p) != {"sample", "ttl"}
                or p["sample"] is not True
                or type(p["ttl"]) is not int
                or p["ttl"] != 300
            ):
                raise ValueError("Start a separate five-minute Project Fjord sample.")
            if not self.safety_acknowledged:
                raise ValueError("Acknowledge the notice before starting a share.")
        if publish and self.relay == DEFAULT_RELAY and not self.relay_accepted:
            raise ValueError("Accept the PCP Relay Terms or choose another connection before sharing.")
        reviewed, self.reviewed_fs = self.reviewed_fs, None
        if "personal_memory" in p:
            # A dedicated grant, independent of checkboxes, search, staged files and screen.
            if (
                not publish
                or set(p) != {"personal_memory", "write", "ttl"}
                or p["personal_memory"] is not True
                or p["write"] is not True
                or type(p["ttl"]) is not int
                or p["ttl"] not in (300, 900, 1800, 3600)
                or self.projects.current is not None
                or self.data is not self.personal
            ):
                raise ValueError("Open personal memory and confirm read and write access.")
            if not self.safety_acknowledged:
                raise ValueError("Acknowledge the notice before starting a share.")
            active = await asyncio.to_thread(self.personal.memory_records)
            session = Share(
                self.personal,
                {row["id"]: row["text"] for row in active},
                [],
                None,
                p["ttl"],
                personal_memory=True,
                collaborate=True,
                write=True,
                memory_info={row["id"]: row for row in active},
            )
            # The live summary uses the dynamic count. Never restore an individual selection.
            session.selection_ids = {"memory": [], "files": [], "uploads": []}
            return await self._publish(session)
        if "sample" in p:
            return await self._publish(Share.fjord_sample())
        write = p.get("write", False)
        if type(write) is not bool or ("write" in p and "allow_note" in p):
            raise ValueError("Invalid permission.")
        collaborate = p.get("collaborate", False)
        if type(collaborate) is not bool or (collaborate and not write):
            raise ValueError("Collaboration requires Allow write.")
        if "terminal" in p and "folder" in p:
            if (
                not publish
                or p["terminal"] is not True
                or type(p.get("ttl")) is not int
                or p["ttl"] != 300
                or set(p) - {"write"} != {"terminal", "ttl", "folder"}
                or ("write" in p and not write)
                or not isinstance(p["folder"], str)
            ):
                raise ValueError("Choose one folder for a five-minute terminal session.")
            fs = await asyncio.to_thread(scoped_folder, Path(p["folder"]), self.pref.parent)
            terminal = FolderTerminal(fs, write=write)
            return await self._publish(Share(self.data, {}, [], None, 300, terminal=terminal, write=write))
        if "folder" in p:
            raise ValueError("Folder access requires a separate terminal session.")
        if "terminal" in p:
            if (
                not publish
                or set(p) != {"terminal", "ttl"}
                or p["terminal"] is not True
                or type(p["ttl"]) is not int
                or p["ttl"] != 300
            ):
                raise ValueError("Start a separate five-minute diagnostic share.")
            fs = await asyncio.to_thread(self._filesystem)
            return await self._publish(Share(self.data, {}, [], None, 300, terminal=Diagnostics(fs)))
        if "computer" in p:
            if (
                not publish
                or set(p) - {"write"} != {"computer", "ttl"}
                or p["computer"] is not True
                or type(p["ttl"]) is not int
                or p["ttl"] != 300
            ):
                raise ValueError("Start a separate five-minute computer share.")
            # A drive attached while the consent dialog is open cannot expand the selection.
            computer = Computer(reviewed or await asyncio.to_thread(self._filesystem))
            return await self._publish(Share(self.data, {}, [], None, 300, computer=computer, write=write))
        project = self.projects.current
        if p.get("project_id") != (project["id"] if project else None):
            raise ValueError("The active project changed. Review your selection again.")
        mids = _ids(p.get("memories", []))
        fids = _ids(p.get("files", []))
        sid = p.get("screen")
        allow_note = p.get("allow_note", False)
        if type(allow_note) is not bool:
            raise ValueError("Invalid permission.")
        if not (mids or fids or sid or allow_note or write):
            raise ValueError("Choose at least one item to share.")
        if sid and (sid != self.selected_screen or sid not in self.screens):
            raise ValueError("Preview the capture source first.")
        screen = self.screens[sid] if sid else None
        if screen and not getattr(screen, "ready", True):
            raise ValueError("Choose and preview the capture source again.")
        ttl = p.get("ttl", 1800)
        if type(ttl) is not int or ttl not in (300, 900, 1800, 3600):
            raise ValueError("Invalid share duration.")
        if screen:
            ttl = min(ttl, 300)
        metadata = (
            {row["id"]: row for row in await asyncio.to_thread(self.data.memory_records)} if mids else {}
        )
        notes = {key: row["text"] for key, row in metadata.items()}
        if not set(mids) <= notes.keys():
            raise ValueError("A selected note is no longer available.")
        selected = {key: notes[key] for key in mids}
        entries = await asyncio.to_thread(self.data.entries, fids)
        if not publish:
            return dict(memories=selected, entries=entries, ttl=ttl, screen=screen.label if screen else None)
        session = Share(
            self.data,
            selected,
            entries,
            screen,
            ttl,
            allow_note=allow_note,
            collaborate=collaborate,
            kind=self.capture_kind,
            write=write,
            originals=any(k in self.files for k in fids),
            uploads=any(k not in self.files for k in fids),
            memory_info={k: metadata[k] for k in mids},
            project_name=project["name"]
            if project and (mids or write or any(k not in self.files for k in fids))
            else None,
        )
        session.selection_ids = {
            "memory": list(mids),
            "files": [key for key in fids if key in self.files],
            "uploads": [key for key in fids if key not in self.files],
        }
        return await self._publish(session)

    async def _publish(self, session):
        if not session.screen:
            await close_sources(self.screens.values())
            self.selected_screen = None
            self.screens.clear()
        if isinstance(session.screen, Picker):
            try:
                # Confirm that the exact source reviewed by the owner is still live.
                await session.screen.start()
            except (ValueError, asyncio.CancelledError):
                await session.disconnect()
                self.selected_screen = None
                self.screens.clear()
                await asyncio.to_thread(self.data.entries, [])
                raise
        self.ended = ""
        try:
            if self.relay == "local":
                session.url = self.local_url + "/" + session.cap
                if session.computer:
                    session.computer.direct = True
                for browser in (session.memory, session.editor_memory):
                    if browser and (session.v2 or not session.writer):
                        browser.direct = True
            else:
                await session.connect(self.relay)
        except Exception:
            await session.disconnect()
            if getattr(session.screen, "picker", False):
                self.selected_screen = None
                self.screens.clear()
            if session.data is not None:
                await asyncio.to_thread(session.data.entries, [])
            raise ValueError("Connection failed. Check your internet connection and relay address.") from None
        self.share = session
        session.task = asyncio.create_task(self.run_share(session))
        return session.public()

    async def run_share(self, session):
        try:
            async with asyncio.timeout(session.ttl):
                if session.ws and session.computer and not session.write:
                    await session.serve_computer_reads()
                    return
                while session.live():
                    if session.ws:
                        await session.answer()
                    else:
                        await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            pass
        except Exception:
            self.ended = "Connection lost. The link is no longer active."
        finally:
            if self.share is session and not session.closed:
                self.ended = self.ended or "Your share has expired."
                await self.stop()

    async def stop(self):
        session = self.share
        self.reviewed_fs = None
        if not session:
            await close_sources(self.screens.values())
            self.screens.clear()
            self.selected_screen = None
            return
        self.share = None
        session.closed = True
        if session.task is not asyncio.current_task():
            session.task.cancel()
            with suppress(asyncio.CancelledError):
                await session.task
        await session.disconnect()
        self.screens.clear()
        self.selected_screen = None
        if session.data is not None:
            await asyncio.to_thread(session.data.entries, [])

    async def http(self, q):
        # The loopback server and the relay consume the same authorized projection.
        # Neither can reach owner commands or request a filesystem path.
        session = self.share
        if (
            not session
            or not session.live()
            or q.headers.get("host") != self.local_url[7:]
            or self.relay != "local"
        ):
            return Response(status_code=404)
        rejected = await guard(q, self.local_url)
        if rejected is not None:
            return rejected
        path = q.scope["raw_path"].decode("ascii")
        entry = re.fullmatch(r"/([A-Za-z0-9_-]{22})(/.*)?", path)
        if not entry:
            return Response(status_code=404)
        cap = entry[1]
        suffix = entry[2] or ""
        writer = (
            session.writer if session.writer and secrets.compare_digest(cap, session.writer.cap) else None
        )
        if not writer and not secrets.compare_digest(cap, session.cap):
            return Response(status_code=404)
        base = self.local_url + "/" + cap
        if preview(q):
            return Response(status_code=204)
        match = re.fullmatch(r"(?:/([A-Za-z0-9_-]{1,64}))?(?:/s/[a-zA-Z0-9_-]{16})?", suffix)
        browser = session.editor_memory if writer else session.memory
        search = (
            search_request(cap, suffix, folder=session.folder, memory=bool(browser))
            if (session.computer or session.folder or (browser and browser.direct))
            and suffix.startswith("/n/")
            else None
        )
        if writer and not search and (not match or suffix in ("/write", "/writes")):
            response = await writer_request(
                q,
                suffix,
                base,
                None if session.write else writer.nonce,
                0 if session.write else writer.state,
                session.menu_key,
                session.execute,
                folder=session.folder,
                writer_links=session.writer_links,
            )
            return response if session.live() else Response(status_code=404)
        if search:
            if q.scope["query_string"]:
                return Response(status_code=400)
        if not match and not search:
            return Response(status_code=404)
        node = (match[1] if match else None) or "root"
        try:
            page = await session.read(
                node, editor=bool(writer), search=(search["nonce"], search["program"]) if search else None
            )
            if "mime" in page:
                return _binary(page)
            media = negotiate_media_type(q.headers.get("accept"))
            if not media:
                return Response(status_code=406)
            text = render(
                **page,
                base_url=base,
                writer=(writer.nonce, writer.state) if writer and not session.write else None,
                writable=bool(writer and session.write),
                writer_links=session.writer_links if writer else None,
                computer=bool(session.computer),
                folder=session.folder,
                node=node,
                media=media,
                search_result=bool(search),
                expires=datetime.fromtimestamp(session.expires, timezone.utc).isoformat(),
            )
            return Response(text, media_type=media)
        except (ValueError, KeyError, OSError):
            return Response(status_code=404)

    @asynccontextmanager
    async def listen(self):
        async def handler(scope, receive, send):
            response = await self.http(Request(scope, receive))
            await desktop_headers(response, self.settings)(scope, receive, send)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.local_url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                handler,
                host="127.0.0.1",
                port=0,
                ws="none",
                lifespan="off",
                http="h11",
                loop="asyncio",
                log_level="critical",
                access_log=False,
                proxy_headers=False,
            )
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if task.done():
                    raise RuntimeError("Local service unavailable.")
                await asyncio.sleep(0.01)
            yield
        finally:
            await self.stop()
            server.should_exit = True
            await task
            sock.close()


async def _main():
    home = Path(os.environ["PCP_DESKTOP_DATA_DIR"])
    owner = Desktop(home)
    owner.capture_bridge = await CaptureBridge.from_parent()
    try:
        await _serve_owner(owner)
    finally:
        if owner.capture_bridge:
            await owner.capture_bridge.shutdown()


async def _serve_owner(owner):
    async with owner.listen():
        while line := await asyncio.to_thread(sys.stdin.buffer.readline):
            try:
                request = unpack(line.decode(), 1024 * 1024)
                result = await owner.command(request["action"], request["payload"])
                reply = dict(ok=True, result=result)
            except ValueError as exc:
                reply = dict(ok=False, error=str(exc) or "Invalid selection.")
            except Exception:
                reply = dict(ok=False, error="Check your selection and try again.")
            sys.stdout.buffer.write(
                (json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            )
            sys.stdout.buffer.flush()


def main():
    asyncio.run(_main())


if __name__ == "__main__":
    main()
