"""Synthetic Desktop UI tests. Computer, terminal and screen never reach the worker."""

import argparse
import base64
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from html import unescape
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import quote, urlsplit

from PIL import Image
from playwright.sync_api import expect, sync_playwright
from short_prompt import prompt_address

ROOT = Path(__file__).resolve().parents[2]
VERSION = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text("utf-8"))["version"]
NAVIGATION = {
    "memory": "memory",
    "projects": "projects",
    "devices": "device-hub",
    "files": "files",
    "uploads": "files",
    "screen": "device-hub",
    "computer": "device-hub",
    "terminal": "device-hub",
}


def request(link):
    target = urlsplit(link)
    assert target.scheme == "http" and target.hostname == "127.0.0.1" and target.port
    connection = HTTPConnection("127.0.0.1", target.port, timeout=4)
    try:
        connection.request("GET", target.path)
        reply = connection.getresponse()
        return reply.status, reply.read()
    finally:
        connection.close()


def open_item(base, body, label):
    """Follow a numbered Desktop link, constrained to this synthetic loopback share."""
    page = body.decode()
    row = re.search(r"OPEN (\d+) │ " + re.escape(label), page)
    assert row
    address = re.search(r'<a href="([^"]+)">OPEN ' + row[1] + "</a>", page)[1]
    assert address.startswith(base + "/")
    status, content = request(address)
    assert status == 200
    return content


def compose_preview(writer, landing, nonce):
    """Opening SAVE NOTE only reviews this branch. Leave confirmation untouched."""
    anchors = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>([^<]+)</a>')
    page = landing.decode()
    for label in ("COMPOSE", "NUMBERS", "DIGIT 4", "DIGIT 3", "DIGIT 7", "FOLLOW euros.", "PREVIEW"):
        links = anchors.findall(page)
        url = next(unescape(url) for url, text in links if unescape(text).split(" · ")[0] == label)
        assert url.startswith(writer + "/write")
        status, response = request(url)
        assert status == 200
        page = response.decode()
    assert "/note/add/" not in unescape(page)
    review = next(unescape(url) for url, text in anchors.findall(page) if text == "SAVE NOTE")
    assert review.startswith(f"{writer}/write/{nonce}/review/") and "437%20euros" not in review
    status, body = request(review)
    assert status == 200 and b"437 euros." in body
    confirm = next(url for url, label in anchors.findall(body.decode()) if label == "CONFIRM SAVE")
    assert confirm.startswith(f"{writer}/write/{nonce}/confirm/") and "437%20euros" not in confirm
    assert request(writer + "/receipt/" + nonce)[0] == 404


def collaboration_tabs(engine, writer, reader, project_note, hidden_note):
    """Keep editor and reviewer in independent browser contexts on the loopback worker."""
    assert writer != reader

    def only_this_share(base):
        return lambda route: route.continue_() if route.request.url.startswith(base) else route.abort()

    editor, reviewer = engine.new_page(), engine.new_page()
    try:
        for tab, base in [(editor, writer), (reviewer, reader)]:
            assert base.startswith("http://127.0.0.1:")
            tab.set_default_timeout(5000)
            tab.route("**/*", only_this_share(base))
            tab.goto(base)
            expect(tab.locator("pre")).to_contain_text(project_note)
            expect(tab.locator("pre")).not_to_contain_text(hidden_note)
            guide = tab.locator('section[aria-label="Agent instructions"]')
            expect(guide).to_contain_text("ACCESS WRITE ENABLED" if tab == editor else "ACCESS READ ONLY")
            expect(guide).to_contain_text("REFRESH")
        expect(reviewer.get_by_role("link", name="COMPOSE", exact=True)).to_have_count(0)
        assert writer not in reviewer.content()
        for label in (
            "COMPOSE",
            "CUSTOM WORD",
            "LETTER F",
            "LETTER j",
            "LETTER o",
            "LETTER r",
            "LETTER d",
            "PREVIEW EXACT",
            "SAVE NOTE",
            "CONFIRM SAVE",
        ):
            editor.get_by_role("link", name=re.compile("^" + re.escape(label) + "( · |$)")).click()
        expect(editor.locator("pre")).to_contain_text("SAVED AND VERIFIED")
        editor.get_by_role("link", name="RECEIPT", exact=True).click()
        receipt = json.loads(editor.inner_text("body"))
        assert receipt["saved"] and receipt["code"] == "RECEIPT" and receipt["note"] == "Fjord"
        marker = f"note.{receipt['id']} │ Fjord"
        expect(reviewer.locator("pre")).not_to_contain_text(marker)
        reviewer.get_by_role("link", name="REFRESH", exact=True).click()
        expect(reviewer.locator("pre")).to_contain_text(marker)
        assert writer not in reviewer.content() and receipt["target"] not in reviewer.content()
    finally:
        editor.close()
        reviewer.close()


def check(home, worker, engine):
    def documents(label):
        names = [home / f"{label} {name}.txt" for name in ("alpha", "beta")]
        for path in names:
            path.write_text(f"Test content for {path.name}", encoding="utf-8")
        return names

    def directories(label):
        choices = [home / parent / label for parent in ("North", "South")]
        for path in choices:
            path.mkdir(parents=True)
            (path / "plan.txt").write_text(f"Team {path.parent.name}", encoding="utf-8")
        return choices

    source = home / "Résumé & test.txt"
    source.write_text("Archive version 437", encoding="utf-8")
    dropped = home / "Fjord summary.md"
    dropped.write_text("Approved project copy", encoding="utf-8")
    native = []
    picked_files = [source]
    picked_folders = []
    pick_requests = []
    pending_pick = None
    batches = []
    starts = []
    hosted = None
    expire_hosted = False
    hosted_url = "https://quick.invalid/synthetic-reader"
    policy_pages = []
    armed = pending = None
    files_armed = False
    shortcut_changes = []
    active_project = None
    clipboard = []
    calls = []
    previews = []
    picker = False
    released = 0
    computer_requests = []
    terminal_requests = []
    collaboration_requests = []
    personal_sessions = []
    write_consents = []
    wrong_memory_scope = simulate_unverified = False
    terminal_folder = home / "Fixture folder"
    terminal_folder.mkdir()
    pending_folder = None
    cancel_folder = False
    local = False
    fail_copy = False
    fail_start = False
    wrong_source = False
    computer = None
    terminal = None
    terminal_url = "https://terminal.invalid/synthetic-reader"
    terminal_writer = "https://terminal.invalid/synthetic-writer"
    confirmation = "cancel"
    activity = ["Open · Plan <private test>", "Search · Demo", "Open · Demo file"]
    computer_url = "https://computer.invalid/synthetic-reader"
    computer_writer = "https://computer.invalid/synthetic-writer"
    screen_session = None
    live_display = False
    screen_url = "https://screen.invalid/synthetic-reader"
    screen_writer = "https://screen.invalid/synthetic-private-writer"
    image = io.BytesIO()
    Image.new("RGB", (380, 140), "#2c6c54").save(image, "JPEG")
    preview = "data:image/jpeg;base64," + base64.b64encode(image.getvalue()).decode("ascii")

    def invoke(command, args=None):
        nonlocal local, computer, terminal, released, screen_session, armed, pending, active_project
        nonlocal files_armed
        nonlocal pending_folder, pending_pick, hosted
        args = args or {}
        native.append(command)
        if command == "system_locale":
            assert args == {}
            return "en-US"
        if command == "set_ui_language":
            assert set(args) == {"language"} and args["language"] in ("en", "pt-BR", "hi", "de", "id")
            return args["language"]
        if command == "license_text":
            assert not args
            return (ROOT / "LICENSE").read_text(encoding="utf-8")
        if command == "relay_terms":
            assert not args
            return {
                lang: (ROOT / "desktop/legal" / name).read_text(encoding="utf-8")
                for lang, name in (("en", "relay-terms.txt"), ("de", "relay-regeln.txt"))
            }
        if command == "open_policy":
            assert args["page"] in ("terms", "regeln", "privacy")
            policy_pages.append(args["page"])
            return
        if command in ("app_version", "open_github"):
            assert args == {}
            return VERSION if command == "app_version" else None
        if command == "set_quick_shortcut":
            assert set(args) == {"enabled"} and isinstance(args["enabled"], bool)
            shortcut_changes.append(args["enabled"])
            return args["enabled"]
        if command == "project_drop_target":
            files_armed = args == {"projectId": None, "files": True}
            assert files_armed or set(args) == {"projectId"}
            key = args["projectId"]
            if key is not None:
                assert active_project and key == active_project["id"] and re.fullmatch("[a-f0-9]{32}", key)
            if key != armed or key is None:
                pending = None
            armed = key
            return
        if command in ("pick_files", "pick_folders"):
            assert set(args) == {"quickShare"} and type(args["quickShare"]) is bool
            selected = picked_files if command == "pick_files" else picked_folders
            paths = [str(path) for path in selected]
            assert all(path.is_relative_to(home) for path in selected)
            pick_requests.append((command, args["quickShare"], paths))
            pending_pick = paths or None
            return paths
        if command == "pick_folder":
            pending_pick = None
            pending_folder = None if cancel_folder else str(terminal_folder)
            return pending_folder
        if command == "copy_text":
            if fail_copy:
                raise RuntimeError("Clipboard unavailable")
            clipboard.append(args["text"])
            return
        assert command == "desktop"
        action, payload = args["action"], args["payload"]
        calls.append(action)
        if action in ("select_files", "add_uploads"):
            if not pending_pick or payload != {"paths": pending_pick}:
                raise AssertionError("Only the most recent synthetic selection can enter the worker")
            pending_pick = None
            if pick_requests[-1][1]:
                assert action == "select_files"
        if action == "start":
            starts.append(payload.copy())
        if action in ("start", "stop", "create_project", "select_project"):
            pending_pick = None
        if action == "set_write_consent":
            assert set(payload) == {"allowed"} and type(payload["allowed"]) is bool
            write_consents.append(payload["allowed"])
            return payload["allowed"]
        if action == "acknowledge_safety":
            assert payload == {"accepted": True}
            payload["version"] = VERSION
        if action in ("create_project", "select_project", "start"):
            armed = pending = None
            files_armed = False
        if action == "files_drop":
            if not files_armed or not pending or payload != {"token": pending}:
                raise ValueError("Drop the files again.")
            pending = None
            args = {"action": "select_files", "payload": {"paths": [str(dropped)]}}
        if action == "project_drop":
            # Just like the native bridge, accept an armed, single-use token only.
            if not pending or not armed or payload != {"project_id": armed, "token": pending}:
                raise ValueError("Open the project and drop the files again.")
            pending = None
            args = {"action": action, "payload": {"project_id": armed, "paths": [str(dropped)]}}
        if action == "about":
            raise AssertionError("About uses the native app version, not owner data")
        # Always intercept this mode, even when Python assertions are disabled.
        # The worker must never enumerate or share the test machine.
        if action == "computer_info":
            assert payload == {}
            return dict(roots=["Demo <folder>", "Sample"], excluded=["System files", "Credentials"])
        if hosted is not None:
            if action == "stop":
                hosted = None
                return True
            if action == "state" and payload == {"brief": True}:
                if expire_hosted:
                    hosted = None
                    return dict(session=None, ended="Sharing expired.")
                return dict(session=hosted, project=active_project)
            raise AssertionError("Unexpected action during a simulated hosted file share")
        if "terminal" in payload or "folder" in payload:
            terminal_requests.append(payload.copy())
            expected = {"terminal": True, "ttl": 300}
            folder = "folder" in payload
            writable = payload.get("write") is True
            if folder:
                assert pending_folder == str(terminal_folder)
                expected["folder"] = pending_folder
                pending_folder = None
                if writable:
                    expected["write"] = True
            assert action == "start" and payload == expected
            terminal = dict(
                terminal=True,
                folder=folder,
                write=writable,
                liveScreen=False,
                writes=0,
                reads=0,
                activity=[],
                expires=int(time.time()) + 300,
                url=terminal_url,
                prompt="Synthetic diagnostics.\n" + (terminal_writer if writable else terminal_url),
            )
            return terminal
        if terminal is not None:
            if action == "stop":
                terminal = None
                return True
            if action == "state" and payload == {"brief": True}:
                terminal_activity = "Terminal · files" if terminal["folder"] else "Diagnostics · CPU"
                terminal.update(reads=1, activity=[terminal_activity])
                return dict(session=terminal, project=active_project)
            raise AssertionError("Unexpected action during a synthetic terminal share")
        if payload.get("screen"):
            if action != "start":
                raise AssertionError("Unexpected screen action")
            if picker:
                raise ValueError("Synthetic picker share failed")
            writable = payload.get("write", False)
            screen_session = dict(
                liveScreen=payload["screen"] == "window" or live_display,
                url=screen_url,
                prompt="Open the synthetic screen.\n" + (screen_writer if writable else screen_url),
                reads=0,
                expires=int(time.time()) + 300,
                write=writable,
                writes=0,
                activity=[],
            )
            return screen_session
        if screen_session is not None:
            if action == "stop":
                screen_session = None
                return True
            if action == "state" and payload == {"brief": True}:
                return dict(session=screen_session, project=active_project)
            raise AssertionError("Unexpected action during a synthetic screen share")
        if "computer" in payload:
            computer_requests.append(payload.copy())
            assert action == "start" and payload in (
                {"computer": True, "ttl": 300},
                {"computer": True, "ttl": 300, "write": True},
            )
            writable = payload.get("write", False)
            if confirmation == "cancel":
                return None
            if confirmation == "error":
                raise ValueError("Synthetic relay unavailable")
            computer = dict(
                computer=True,
                reads=0,
                expires=int(time.time()) + 300,
                url=computer_url,
                prompt="Use the synthetic files.\n" + (computer_writer if writable else computer_url),
                write=writable,
                writes=0,
                saved=None,
                activity=[],
            )
            return computer
        if computer is not None:
            if action == "stop":
                computer = None
                return True
            if action == "state" and payload == {"brief": True}:
                if confirmation == "expire":
                    computer = None
                    return dict(session=None, ended="Sharing expired.")
                computer.update(reads=2, activity=activity)
                if computer["write"]:
                    computer.update(writes=4, saved={"id": "14", "note": "Synthetic latest note"})
                return dict(session=computer, project=active_project)
            raise AssertionError("Unexpected action during a synthetic computer share")
        if action == "screens":
            kind = payload["kind"]
            assert kind in ("window", "display")
            if picker:
                return [{"id": kind, "label": "macOS picker", "live": True, "kind": kind, "picker": True}]
            options = [{"id": kind, "label": "Synthetic " + kind, "live": kind == "window" or live_display}]
            if kind == "window":
                options.append({"id": "window-2", "label": "Budget <example>", "live": True})
            return options
        if action == "screen_preview":
            target = payload["id"]
            if target is None:
                released += 1
                return True
            if picker == "cancel":
                raise ValueError("No source selected. Choose a window or display in the macOS picker.")
            if picker == "denied":
                raise ValueError("macOS denied capture after selection. Code SC-ACCESS.")
            previews.append(target)
            kind = target.split("-")[0]
            if wrong_source:
                kind = "display"
            return dict(
                image=preview,
                kind=kind,
                label="Synthetic " + target,
                live=bool(picker) or kind == "window" or live_display,
            )
        if action == "start" and not local:
            # Hosted quick shares stop at the host boundary. Only synthetic picker results are allowed.
            assert calls.count("accept_relay_terms") == 1 and pick_requests[-1][1]
            assert payload["files"] == [item["id"] for item in batches[-1]]
            assert not any(payload.get(key) for key in ("memories", "screen", "write", "collaborate"))
            hosted = dict(
                url=hosted_url,
                prompt="Synthetic file share.\n" + hosted_url,
                reads=0,
                write=False,
                liveScreen=False,
                expires=int(time.time()) + 1800,
            )
            return hosted
        if action == "start" and (not local or payload.get("screen") or "allow_note" in payload):
            raise AssertionError("Only ordinary local shares may reach the sidecar")
        if action == "start" and fail_start:
            assert pick_requests[-1][1] and batches[-1]
            assert payload["files"] == [item["id"] for item in batches[-1]]
            raise ValueError("Synthetic connection failed before publication.")
        if action == "start" and payload.get("personal_memory"):
            assert active_project is None and local
            assert payload == {"personal_memory": True, "write": True, "ttl": payload["ttl"]}
            assert calls[-2] == "set_write_consent" and write_consents[-1] is True
        if action == "start" and payload.get("collaborate"):
            assert payload["write"] is True and payload["collaborate"] is True
            assert payload["project_id"] == active_project["id"] and payload["memories"] and payload["files"]
            collaboration_requests.append(payload.copy())
        if action == "set_relay":
            if payload["relay"] != "local":
                raise AssertionError("Only loopback is available in this test")
            local = True
        worker.stdin.write(json.dumps(args) + "\n")
        worker.stdin.flush()
        result = json.loads(worker.stdout.readline())
        if not result["ok"]:
            raise ValueError(result.get("error", "Unable to complete request"))
        response = result["result"]
        if action == "start" and payload.get("personal_memory"):
            assert response["personalMemory"] and response["collaborate"] and response["write"]
            personal_sessions.append(response.copy())
            if wrong_memory_scope:
                response["personalMemory"] = False
        if action == "state" and simulate_unverified and response.get("session"):
            assert response["session"]["personalMemory"]
            response["session"]["unverified"] = True
        if action in ("select_files", "add_uploads"):
            batches.append(response)
        if action == "state":
            active_project = response["project"]
        if action in ("select_project", "create_project"):
            active_project = response
        return response

    page = engine.new_page(viewport={"width": 912, "height": 760})
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(re.compile("^https?://"), lambda route: route.abort())
    page.expose_function("desktopInvoke", invoke)
    page.add_init_script("""window.__TAURI__={core:{invoke:async(cmd,args)=>{
      const result = await window.desktopInvoke(cmd,args)
      if (window.delayPreview && args?.action === 'screen_preview' && args.payload.id) {
        await new Promise(resolve => { window.completePreview = resolve })
      }
      if (window.delaySelection &&
          (window.delaySelection === cmd || window.delaySelection === args?.action)) {
        await new Promise(resolve => { window.completeSelection = resolve })
      }
      return result
    }}}""")
    page.goto((ROOT / "desktop/ui/index.html").as_uri())
    expect(page.locator("#status")).to_have_text("Ready")
    expect(page).to_have_title("Freebotter")
    expect(page.locator(".brand")).to_contain_text("Freebotter")
    expect(page.locator(".beta")).to_contain_text("beta")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    assert "system_locale" in native and "set_ui_language" in native
    page.evaluate("document.fonts.ready")

    def capture(name):
        if output := os.environ.get("PCP_PREVIEWS"):
            Path(output).mkdir(exist_ok=True, parents=True)
            page.mouse.move(10, 5)
            expect(page.locator("#toast")).to_be_hidden(timeout=6000)
            page.screenshot(path=str(Path(output) / f"{name}.png"))

    def action(name):
        if name in NAVIGATION:
            parent = NAVIGATION[name]
            page.locator(f'#sources [data-do="{parent}"]').click()
            if parent != name and name != "devices":
                page.locator(f'#workspace [data-do="{name}"]').click()
            return
        page.locator(f'[data-do="{name}"]:visible').last.click()

    def quick(kind):
        action("quick")
        expect(page.locator("#modal-heading")).to_have_text("Quick share")
        action("quick-" + kind)

    def prompt_url(*, write=False):
        url = prompt_address(clipboard[-1], write=write)
        assert url.startswith("http://127.0.0.1:")
        return url

    def check_tasks(reader, writer, *titles):
        """Every example copies the chosen task with the reader address, even for an editor."""
        for index, title in enumerate(titles):
            before = len(clipboard)
            action("examples")
            choices = page.locator('#dialog [data-do="copy-example"]')
            expect(choices).to_have_count(len(titles))
            example = choices.nth(index)
            expect(example.locator("b")).to_have_text(title)
            task = example.locator("span").inner_text()
            example.click()
            idle()
            assert len(clipboard) == before + 1
            text = clipboard[-1]
            assert task in text.splitlines() and writer.rsplit("/", 1)[-1] not in text
            assert prompt_address(text) == reader

    def close():
        action("close")
        expect(page.locator("#dialog")).not_to_be_visible()

    def idle():
        page.wait_for_function("() => !working")

    def personal_controls():
        expect(page.locator('#sources [aria-current="page"]')).to_have_attribute("data-do", "memory")
        expect(opt_in).to_have_count(0)
        expect(share).to_have_count(0)
        expect(memory_share).to_be_enabled()
        expect(page.locator("#duration")).to_be_enabled()
        expect(
            page.locator(
                '#library input[type="checkbox"], #library [data-do="toggle-all"], '
                '#memory-kind option[value="selected"], [data-do="copy-memory"], '
                '#footer [data-do="share-here"], #footer [data-do="collaborate"]'
            )
        ).to_have_count(0)

    def memory_notice():
        personal_controls()
        expect(memory_share).to_have_text("Share memory")
        before = len(starts), len(clipboard), len(write_consents)
        memory_share.click()
        expect(page.locator('#dialog [data-do="confirm-memory"]')).to_have_text("Start & copy prompt")
        expect(page.locator("#dialog")).to_contain_text(re.compile("data loss", re.I))
        expect(page.locator("#dialog")).to_contain_text("read, add and change memories")
        expect(page.locator("#dialog")).to_contain_text("Filters only change this view")
        expect(page.locator("#dialog")).to_contain_text("Archives, projects, files and screens stay private")
        expect(page.locator("#accept-relay")).to_have_count(0)
        assert before == (len(starts), len(clipboard), len(write_consents))

    def start_memory(count, duration):
        memory_notice()
        expect(page.locator("#dialog")).to_contain_text(f"All active memories · {count}")
        expect(page.locator("#dialog")).to_contain_text(f"Read & write · {duration // 60} min")
        before = len(personal_sessions), len(clipboard)
        action("confirm-memory")
        expect(page.locator("#status")).to_have_text("Sharing")
        idle()
        assert (len(personal_sessions), len(clipboard)) == (before[0] + 1, before[1] + 1)
        assert starts[-1]["ttl"] == duration
        session = personal_sessions[-1]
        assert session["sharedNotes"] == count and clipboard[-1] == session["prompt"]
        expect(page.locator("#title")).to_have_text("Memory sharing is on")
        expect(page.locator("#live .shared-items")).to_have_text(f"Memories · {count}")
        expect(page.locator("#live")).to_contain_text("Read & write")
        expect(
            page.locator(
                '#live [data-do="reviewer"], #live [data-do="examples"], #live [data-do="copy"], #live [data-do="live-text"]'
            )
        ).to_have_count(0)
        writer = prompt_url(write=True)
        assert "personal Freebotter memory" in clipboard[-1]
        assert writer not in page.content() and session["url"] not in page.content()
        return writer

    def reset():
        expect(page.locator("#status")).to_have_text("Ready")
        idle()
        if page.locator('#sources [data-do="memory"][aria-current="page"]').count():
            personal_controls()
        else:
            expect(opt_in).not_to_be_checked()
            expect(share).to_be_disabled()
        expect(page.locator('[data-do="review"]:visible')).to_have_count(0)
        expect(page.locator('[data-do="clear-screen"]:visible')).to_have_count(0)

    def stop():
        action("stop")
        reset()

    def no_temporary_files(*names, screenshot=None):
        action("files")
        expect(page.locator("#library .empty")).to_be_visible()
        expect(page.locator('#library input[data-kind="files"]')).to_have_count(0)
        expect(page.locator('#library [data-do="toggle-all"]')).to_have_count(0)
        expect(page.locator('[data-do="share-here"]')).to_have_count(0)
        expect(share).to_be_disabled()
        for name in names:
            expect(page.locator("#library")).not_to_contain_text(name)
        if screenshot:
            capture(screenshot)

    def fits():
        for width, height in [(640, 540), (840, 690), (1100, 800), (912, 760)]:
            page.set_viewport_size({"width": width, "height": height})
            measured = page.evaluate("document.documentElement.scrollWidth")
            assert measured <= width, f"{measured}px content at {width}×{height}"

    share = page.locator('[data-do="share"]')
    memory_share = page.locator('#footer [data-do="share-memory"]')
    opt_in = page.locator("#allow-write")
    expect(opt_in).to_have_count(0)
    expect(share).to_have_count(0)
    accept = page.locator("#accept-license")
    proceed = page.locator('[data-do="acknowledge"]')
    expect(page.locator("#welcome")).to_contain_text("Free software. Yours to keep.")
    expect(page.locator("#welcome")).to_contain_text("Using our hosted relay is optional")
    action("license")
    expect(page.locator("#modal-heading")).to_have_text("Free software. Yours to keep.")
    expect(page.locator(".license-full")).to_have_text((ROOT / "LICENSE").read_text(encoding="utf-8"))
    expect(accept).not_to_be_checked()
    expect(proceed).to_be_disabled()
    close()
    capture("notice")
    fits()
    page.keyboard.press("Escape")
    expect(proceed).to_be_visible()
    accept.check()
    expect(proceed).to_be_enabled()
    accept.uncheck()
    expect(proceed).to_be_disabled()
    page.reload()
    expect(accept).to_be_visible()
    expect(accept).not_to_be_checked()
    assert "acknowledge_safety" not in calls
    accept.check()
    action("acknowledge")
    coach = page.locator("#coach")
    heading = coach.locator("#coach-title")
    expect(page.locator("#workspace")).to_be_visible()
    expect(page.locator("#welcome")).to_be_hidden()
    expect(page.locator('[data-do="start-sample"]')).to_have_count(0)
    expect(page.locator("#dialog")).not_to_be_visible()
    expect(coach).to_be_visible()
    expect(heading).to_have_text("Choose what to share")
    expect(coach.locator("[data-guide=next]")).to_be_focused()
    personal_controls()
    # A queued native event must not open a picker or change a selection
    # while the user is focused on onboarding.
    page.evaluate("""() => {
        window.dispatchEvent(new CustomEvent('freebotter-action', {detail:'quick-files'}))
        window.dispatchEvent(new CustomEvent('files-drop', {detail:{token:'c'.repeat(32),count:1}}))
    }""")
    idle()
    assert "files_drop" not in calls and not pick_requests
    capture("workspace-tour")
    page.keyboard.press("Escape")
    expect(coach).to_be_hidden()
    reset()
    page.reload()
    reset()
    expect(coach).to_be_hidden()
    expect(page.locator("#welcome")).to_be_hidden()

    # A local preference survives restart, "Automatic" restores the OS choice.
    page.locator("#language").select_option("pt-BR")
    idle()
    expect(page.locator("#section-title")).to_have_text("Memória")
    page.reload()
    expect(page.locator("#section-title")).to_have_text("Memória")
    expect(coach).to_be_hidden()
    idle()
    action("settings")
    page.locator("#language-preference").select_option("auto")
    action("settings-save")
    reset()
    page.reload()
    reset()
    expect(page.locator("#language")).to_have_value("auto")
    expect(page.locator("html")).to_have_attribute("lang", "en")

    # Resume the tour manually. No step should trigger the highlighted action.
    action("tour")
    expect(heading).to_have_text("Choose what to share")
    coach.locator("[data-guide=next]").click()
    expect(heading).to_have_text("Save your first memory")
    page.keyboard.press("ArrowRight")
    expect(heading).to_have_text("You control access")
    page.keyboard.press("ArrowLeft")
    expect(heading).to_have_text("Save your first memory")
    coach.locator("[data-guide=back]").click()
    expect(heading).to_have_text("Choose what to share")
    for label in ("Save your first memory", "You control access", "Paste into your chat"):
        coach.locator("[data-guide=next]").click()
        expect(heading).to_have_text(label)
    coach.get_by_role("button", name="Done", exact=True).click()
    expect(coach).to_be_hidden()
    reset()
    assert not starts and not pick_requests and not clipboard and not previews
    assert not {"start", "add_memory", "set_write_consent", "accept_relay_terms"}.intersection(calls)

    action("settings")
    action("tour")
    expect(coach).to_be_visible()
    coach.locator("[data-guide=skip]").click()
    expect(coach).to_be_hidden()
    memory_tip = page.locator("[data-tip=memory]")
    memory_tip.focus()
    page.keyboard.press("Enter")
    expect(heading).to_have_text("Memory")
    expect(coach.locator("#coach-body")).to_contain_text("read, add and edit all active memories")
    coach.get_by_role("button", name="Done", exact=True).click()
    expect(memory_tip).to_be_focused()
    expect(coach).to_be_hidden()

    # Each main area and each nested tool has its own first visit. Check
    # both the compact four-entry navigation and the full desktop layout.
    sections = {
        "projects": "Projects",
        "devices": "Computer use",
        "files": "FileShare",
        "uploads": "Infinite Uploads",
        "screen": "Screen sharing",
        "computer": "Share computer",
        "terminal": "Terminal",
    }

    def finish_tour():
        titles = []
        for _ in range(6):
            titles.append(heading.inner_text())
            expect(coach.locator("#coach-body")).not_to_be_empty()
            next_step = coach.locator("[data-guide=next]")
            last = next_step.inner_text().strip() == "Done"
            next_step.click()
            if last:
                break
        expect(coach).to_be_hidden()
        assert len(titles) >= 2 and len(set(titles)) == len(titles), titles
        return titles

    before_tours = len(calls)
    for section, title in sections.items():
        if section == "files":
            page.set_viewport_size({"width": 640, "height": 540})
        primary = page.locator(
            '#sources :is([data-do="memory"], [data-do="projects"], [data-do="device-hub"], [data-do="files"]):visible'
        )
        expect(primary).to_have_count(4)
        expect(primary).to_contain_text(["Memory", "Projects", "Computer use", "FileShare"])
        expect(
            page.locator(
                '#sources [data-do="uploads"],#sources [data-do="screen"],#sources [data-do="computer"],#sources [data-do="terminal"]'
            )
        ).to_have_count(0)
        action(section)
        expect(coach).to_be_visible()
        expect(page.locator("body")).to_have_attribute("data-guided", "true")
        expect(heading).to_have_text(title)
        expect(page.locator("#section-title")).to_have_text(title)
        if section == "files":
            page.keyboard.press("Escape")
        elif section == "uploads":
            coach.locator("[data-guide=skip]").click()
        elif section == "screen":
            coach.locator("[data-guide=close]").click()
        else:
            finish_tour()
        expect(coach).to_be_hidden()
        page.set_viewport_size({"width": 912, "height": 760})
        if section == "files":
            # A restart remembers Files without suppressing as-yet unseen sections.
            page.reload()
            reset()
        action("memory")
        idle()
        expect(coach).to_be_hidden()
        action(section)
        idle()
        expect(coach).to_be_hidden()

        # Header replay must stay in the current section, including after
        # opening a short contextual explanation in that same view.
        page.locator(f"[data-tip={section}]").click()
        expect(coach).to_be_visible()
        expect(coach.locator("[data-guide=next]")).to_have_count(0)
        page.keyboard.press("Escape")
        page.locator("#tour-replay").click()
        expect(heading).to_have_text(title)
        expect(page.locator("#section-title")).to_have_text(title)
        topics = finish_tour()
        assert topics[0] == title
        assert {
            "projects": "New project",
            "devices": "Terminal",
            "files": "Drop files or folders here",
            "uploads": "Add files",
            "screen": "One window",
            "computer": "Search names & text",
            "terminal": "Folder commands",
        }[section] in topics
        expect(page.locator("#section-title")).to_have_text(title)
        if section == "devices":
            expect(opt_in).to_have_count(0)
        else:
            expect(opt_in).not_to_be_checked()

    assert set(calls[before_tours:]) <= {"state"}
    assert not starts and not pick_requests and not clipboard and not previews
    assert "pick_folder" not in native
    page.reload()
    reset()
    for section in (*sections, "memory"):
        action(section)
        idle()
        expect(coach).to_be_hidden()
        expect(page.locator('#sources [aria-current="page"]')).to_have_attribute(
            "data-do", NAVIGATION[section]
        )

    # The optional sample is reachable from Settings, with separate relay consent.
    action("settings")
    action("tutorial")
    expect(page.locator("#welcome")).to_contain_text("Try Project Fjord")
    expect(page.locator("#accept-sample-relay")).not_to_be_checked()
    expect(page.locator('[data-do="start-sample"]')).to_be_disabled()
    page.locator("#accept-sample-relay").check()
    expect(page.locator('[data-do="start-sample"]')).to_be_enabled()
    action("sample-draft")
    expect(page.locator("#dialog")).to_contain_text("€470")
    close()
    action("sample-decision")
    expect(page.locator("#dialog")).to_contain_text("€437")
    close()
    action("skip-tutorial")
    reset()
    assert "accept_relay_terms" not in calls and not starts and not clipboard
    assert calls.count("acknowledge_safety") == 1
    page.reload()
    expect(page.locator("#status")).to_have_text("Ready")
    page.wait_for_function("() => !working")
    expect(page.locator("#dialog")).not_to_be_visible()
    personal_controls()
    assert not clipboard

    # Even an empty personal library can receive memories. The user must
    # agree to the scope first, then to the hosted relay independently.
    memory_notice()
    capture("personal-warning")
    page.keyboard.press("Escape")
    expect(page.locator("#dialog")).to_be_hidden()
    memory_notice()
    action("confirm-memory")
    expect(page.locator("#accept-relay")).not_to_be_checked()
    expect(page.locator('[data-do="accept-share"]')).to_be_disabled()
    close()
    assert not starts and not clipboard and not write_consents and "accept_relay_terms" not in calls
    action("files")

    def enable_write():
        opt_in.click()
        expect(opt_in).not_to_be_checked()
        expect(page.locator("#dialog")).to_contain_text("permanent data loss")
        action("confirm-write")
        expect(opt_in).to_be_checked()

    opt_in.click()
    expect(opt_in).not_to_be_checked()
    capture("write-warning")
    page.keyboard.press("Escape")
    expect(page.locator("#dialog")).not_to_be_visible()
    expect(share).to_be_disabled()
    assert "set_write_consent" not in calls
    enable_write()
    opt_in.uncheck()
    page.wait_for_function("() => !working")
    expect(share).to_be_disabled()
    capture("start")
    fits()
    action("devices")
    expect(page.locator('#workspace [data-do="computer"]')).to_be_visible()
    expect(page.locator('#workspace [data-do="terminal"]')).to_be_visible()
    expect(page.locator('#workspace [data-do="screen"]')).to_be_visible()
    action("files")
    action("beta")
    action("github")
    page.wait_for_function("() => !working")
    assert native.count("open_github") == 1
    close()
    page.locator("[data-tip=write]").click()
    expect(heading).to_have_text("Changes may be permanent")
    expect(coach.locator("#coach-body")).to_contain_text("without asking again")
    expect(opt_in).not_to_be_checked()
    page.keyboard.press("Escape")
    expect(coach).to_be_hidden()
    expect(opt_in).not_to_be_checked()
    assert "start" not in calls
    # The first hosted start is intercepted before any tool or relay request.
    action("computer")
    action("start-computer")
    expect(page.locator("#modal-heading")).to_have_text("Share via pcp.cx?")
    expect(page.locator("#accept-relay")).not_to_be_checked()
    expect(page.locator('[data-do="accept-share"]')).to_be_disabled()
    expect(page.locator("#dialog")).to_contain_text("permanent changes or data loss")
    capture("relay-consent")
    fits()
    for i, slug in enumerate(("relay-terms", "relay-regeln")):
        page.locator("#relay-policies summary").nth(i).click()
        expect(page.locator("#relay-policies pre").nth(i)).to_have_text(
            (ROOT / "desktop/legal" / f"{slug}.txt").read_text(encoding="utf-8")
        )
        action(slug)
        page.locator("#relay-policies summary").nth(i).click()
    action("privacy")
    assert policy_pages == ["terms", "regeln", "privacy"]
    expect(page.locator("#accept-relay")).not_to_be_checked()
    close()
    action("terminal")
    action("terminal-folder")
    expect(page.locator("#accept-relay")).to_be_visible()
    assert "pick_folder" not in native
    action("another-connection")
    expect(page.locator("#service")).to_be_visible()
    expect(page.locator("#relay-policies")).to_be_visible()
    assert "accept_relay_terms" not in calls and "start" not in calls and not clipboard
    close()
    # Quick sharing selects locally first, and an abandoned terms dialog never starts anything.
    picked_files = documents("Discard")
    quick("files")
    expect(page.locator("#accept-relay")).to_be_visible()
    assert pick_requests == [("pick_files", True, list(map(str, picked_files)))]
    assert not batches and "select_files" not in calls
    assert all(str(path) not in page.content() for path in picked_files)
    close()
    idle()
    assert not clipboard and not starts and "accept_relay_terms" not in calls
    no_temporary_files("Discard", screenshot="files-after-cancel")
    # Escape cancels a quick folder selection as completely as clicking Cancel.
    picked_folders = directories("Declined")
    quick("folders")
    expect(page.locator("#accept-relay")).to_be_visible()
    assert pick_requests[-1] == ("pick_folders", True, list(map(str, picked_folders)))
    assert all(str(path) not in page.content() for path in picked_folders)
    page.keyboard.press("Escape")
    expect(page.locator("#dialog")).not_to_be_visible()
    idle()
    no_temporary_files("Discard", "Declined")
    assert not batches and not clipboard and not starts and "accept_relay_terms" not in calls
    picked_files = documents("Hosted")
    quick("files")
    expect(page.locator("#accept-relay")).not_to_be_checked()
    assert not clipboard and not starts
    page.locator("#accept-relay").check()
    action("accept-share")
    expect(page.locator("#status")).to_have_text("Sharing")
    idle()
    assert calls.count("accept_relay_terms") == 1
    assert calls.index("accept_relay_terms") < calls.index("start")
    assert clipboard == ["Synthetic file share.\n" + hosted_url] and len(starts) == 1
    assert [item["name"] for item in batches[-1]] == [path.name for path in picked_files]
    assert len(pick_requests) == 3 and pick_requests[-1] == ("pick_files", True, list(map(str, picked_files)))
    assert calls.index("accept_relay_terms") < calls.index("select_files") < calls.index("start")
    expect(page.locator("#live .shared-items")).to_contain_text("Files & folders · 2")
    expire_hosted = True
    reset()
    assert hosted is None
    no_temporary_files("Discard", "Declined", "Hosted", screenshot="files-after-expiry")
    picked_files = [source]
    action("terminal")
    action("start-terminal")
    expect(page.locator("#status")).to_have_text("Sharing")
    idle()
    assert calls.count("accept_relay_terms") == 1
    assert clipboard[-1].endswith(terminal_url)
    action("stop")
    expect(page.locator("#status")).to_have_text("Ready")
    page.reload()
    expect(page.locator("#status")).to_have_text("Ready")
    idle()
    no_temporary_files("Hosted")
    action("terminal")
    action("start-terminal")
    expect(page.locator("#status")).to_have_text("Sharing")
    assert calls.count("accept_relay_terms") == 1
    action("stop")
    expect(page.locator("#status")).to_have_text("Ready")
    terminal_requests.clear()
    clipboard.clear()
    action("settings")
    page.locator("#service").select_option("custom")
    expect(page.locator("#host")).to_be_visible()
    expect(page.locator("#relay-policies")).to_be_hidden()
    page.locator("#service").select_option("local")
    expect(page.locator("#host")).not_to_be_visible()
    page.locator("#appearance").select_option("dark")
    expect(page.locator("html")).to_have_attribute("data-appearance", "dark")
    page.locator("#shortcut").check()
    action("settings-save")
    expect(page.locator("#dialog")).not_to_be_visible()
    assert shortcut_changes == [True]
    page.keyboard.press("Control+,")
    expect(page.locator("#shortcut")).to_be_checked()
    page.locator("#shortcut").uncheck()
    page.locator("#appearance").select_option("light")
    action("settings-save")
    idle()
    assert shortcut_changes == [True, False]

    # A worker reporting a different scope must be stopped before copying.
    action("memory")
    personal_controls()
    page.locator("#duration").select_option("900")
    wrong_memory_scope = True
    memory_notice()
    before_stops = calls.count("stop")
    action("confirm-memory")
    idle()
    expect(page.locator("#toast")).to_contain_text("Access did not match")
    assert calls.count("stop") == before_stops + 1 and not clipboard
    assert write_consents[-2:] == [True, False]
    assert request(personal_sessions[-1]["prompt"].splitlines()[-1])[0] == 404
    wrong_memory_scope = False
    reset()
    empty_writer = start_memory(0, 900)
    status, landing = request(empty_writer)
    assert status == 200 and b"NONCE:" in landing and b"COMPOSE" in landing
    stop()
    assert request(empty_writer)[0] == 404
    page.locator("#duration").select_option("1800")
    action("files")
    expect(opt_in).not_to_be_checked()

    # Replay onboarding on loopback. The handoff must not contain either answer or code.
    page.keyboard.press("Control+k")
    page.locator("#commands").fill("Fjord")
    page.keyboard.press("Enter")
    expect(page.locator("#accept-sample-relay")).to_have_count(0)
    action("sample-text")
    expect(page.locator("#dialog")).to_contain_text("No link was created")
    assert "€470" in clipboard[-1] and "€437" in clipboard[-1] and "http" not in clipboard[-1]
    close()
    action("start-sample")
    idle()
    assert starts[-1] == {"sample": True, "ttl": 300}
    sample_url = prompt_url()
    status, sample_body = request(sample_url)
    assert status == 200 and b"NONCE:" not in sample_body
    code = re.search(rb"FJ-[A-F0-9]{8}", sample_body)[0].decode()
    # A random loopback port or link token can incidentally contain the same digits.
    prompt_body = clipboard[-1].removesuffix(sample_url)
    assert all(value not in prompt_body for value in (code, "470", "437"))
    assert code not in page.content()
    expect(page.locator("#live")).to_contain_text("Project Fjord")
    expect(page.locator("#tour-replay")).not_to_be_visible()
    page.locator("[data-tip=reads]").click()
    expect(heading).to_have_text("Request count")
    expect(coach.locator("#coach-body")).to_contain_text("Automatic previews")
    page.keyboard.press("Escape")
    expect(coach).to_be_hidden()
    expect(page.locator('[data-do="review-note"]')).to_have_count(0)
    page.locator("#answer-code").fill("FJ-WRONG")
    action("check-answer")
    expect(page.locator("#match")).to_contain_text("does not match")
    page.locator("#answer-code").fill(code.lower())
    action("check-answer")
    expect(page.locator(".answer-card")).to_contain_text("€437")
    expect(page.locator(".answer-card")).to_contain_text("note.2 · " + code)
    action("sample-decision")
    expect(page.locator("#dialog")).to_contain_text(code)
    close()
    stop()
    assert request(sample_url)[0] == 404
    expect(page.locator("#library")).not_to_contain_text("€437")
    clipboard.clear()

    # The command palette must navigate without making a share or reading any device.
    page.set_viewport_size({"width": 640, "height": 540})
    page.keyboard.press("Control+k")
    page.locator("#commands").fill("FileShare")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(page.locator("#file-drop")).to_be_visible()
    idle()
    assert files_armed and armed is None
    page.set_viewport_size({"width": 912, "height": 760})
    # Simulate the native one-use event. No file path may enter the webview.
    pending = "b" * 32
    page.evaluate(
        """token=>window.dispatchEvent(new CustomEvent('files-drop',{detail:{token,count:1}}))""", pending
    )
    expect(page.locator("#library")).to_contain_text(dropped.name)
    expect(page.locator('#library input[data-kind="files"]:checked')).to_have_count(1)
    assert pending is None and calls.count("files_drop") == 1
    assert str(dropped) not in page.content() and not clipboard
    action("remove")
    reset()

    # Fail after the native picker and local registration, before any connection starts.
    fail_start = True
    picked_folders = directories("Interrupted")
    quick("folders")
    expect(page.locator("#toast")).to_contain_text("Synthetic connection failed")
    reset()
    assert not clipboard and len(batches[-1]) == 2
    page.reload()
    reset()
    no_temporary_files("Interrupted", "plan.txt", screenshot="files-after-failed-start")
    fail_start = False
    picked_folders = []
    for section in ("how", "about"):
        action("settings")
        action(section)
        expect(page.locator("#dialog")).to_be_visible()
        if section == "about":
            expect(page.locator("#dialog")).to_contain_text("Freebotter")
            expect(page.locator("#dialog")).to_contain_text("Version " + VERSION)
            expect(page.locator("#dialog")).to_contain_text("Thom Heinrich")
            expect(page.locator("#dialog")).to_contain_text("Pirate Context Protocol")
            assert "app_version" in native and "about" not in calls
        else:
            expect(page.locator("#dialog")).to_contain_text("HTTP GET")
            expect(page.locator("#dialog")).to_contain_text("Stop sharing")
        # The centered dialog can move when the illustration acquires its
        # intrinsic height. Check the asset before capturing or clicking Close.
        page.locator("#dialog img").evaluate("image => image.decode()")
        capture(section)
        close()

    # Each source requires an explicit selection. Even a single option must not auto-capture.
    for kind in ("window", "display"):
        previous = calls.count("screen_preview")
        action("screen")
        action("choose-" + kind)
        expect(page.locator("#display")).to_have_value("")
        expect(page.locator('[data-do="use-screen"]')).to_be_disabled()
        expect(page.locator('[data-do="share-screen"]')).to_be_disabled()
        assert calls.count("screen_preview") == previous
        page.locator("#display").select_option(kind)
        expect(page.locator("#image img")).to_be_visible()
        expect(page.locator('[data-do="share-screen"]')).to_be_enabled()
        expect(page.locator("#warning")).to_contain_text("this window" if kind == "window" else "still image")
        if kind == "window":
            page.locator("#display").select_option("window-2")
            expect(page.locator('[data-do="use-screen"]')).to_be_enabled()
            assert previews == ["window", "window-2"]
        capture(kind)
        action("use-screen")
        if kind == "window":
            expect(page.locator("#controls")).to_contain_text("Synthetic window-2")
            before_replay = len(calls), len(clipboard)
            page.locator("#tour-replay").click()
            expect(heading).to_have_text("Screen sharing")
            assert "Change the source" in finish_tour()
            expect(page.locator("#controls")).to_contain_text("Synthetic window-2")
            assert before_replay == (len(calls), len(clipboard))
        expect(page.locator("#duration")).to_have_value("300")
        expect(page.locator("#duration")).to_be_disabled()
        action("clear-screen")
        expect(share).to_be_disabled()

    # A display result must never satisfy a window request.
    wrong_source = True
    action("screen")
    action("choose-window")
    page.locator("#display").select_option("window")
    expect(page.locator("#error")).to_be_visible()
    expect(page.locator("#image img")).not_to_be_visible()
    expect(page.locator('[data-do="use-screen"]')).to_be_disabled()
    expect(page.locator('[data-do="share-screen"]')).to_be_disabled()
    close()
    wrong_source = False
    expect(share).to_be_disabled()

    # The system picker is opened only on explicit local input. A late reply cannot restore access.
    picker = True
    for kind in ("window", "display"):
        count = len(previews)
        action("screen")
        action("choose-" + kind)
        expect(page.locator("#display")).to_have_text(f"Choose a {kind} in macOS")
        assert len(previews) == count
        action("mac-picker")
        expect(page.locator("#image img")).to_be_visible()
        assert previews[-1] == kind
        action("mac-picker")
        expect(page.locator('[data-do="use-screen"]')).to_be_enabled()
        assert len(previews) == count + 2
        action("use-screen")
        expect(page.locator("#duration")).to_have_value("300")
        if kind == "window":
            before = released
            action("share")
            expect(page.locator("#toast")).to_contain_text("Synthetic picker share failed")
            assert released == before + 1
        else:
            action("clear-screen")
        expect(share).to_be_disabled()
    picker = "cancel"
    action("screen")
    action("choose-window")
    before = released
    action("mac-picker")
    expect(page.locator("#dialog")).not_to_be_visible()
    expect(page.locator("#toast")).to_contain_text("No source selected.")
    assert released == before + 1
    picker = "denied"
    action("screen")
    action("choose-window")
    expect(page.locator("#dialog")).to_contain_text("Audio stays off")
    action("mac-picker")
    expect(page.locator("#error")).to_contain_text("SC-ACCESS")
    expect(page.locator("#display")).to_have_text("Choose again in macOS")
    expect(page.locator('[data-do="use-screen"]')).to_be_disabled()
    picker = True
    action("mac-picker")
    expect(page.locator("#error")).to_be_hidden()
    expect(page.locator("#image img")).to_be_visible()
    close()
    picker = True
    action("screen")
    action("choose-display")
    before = released
    page.evaluate("window.delayPreview = true")
    action("mac-picker")
    page.wait_for_function("() => !!window.completePreview")
    close()
    page.evaluate("window.delayPreview = false; window.completePreview()")
    page.wait_for_function("() => !working")
    assert released == before + 1
    expect(share).to_be_disabled()
    picker = False

    # All screen shares above the service boundary use fake images and non-routable URLs.
    fresh = page.get_by_role("button", name="Copy fresh view")
    for kind, writable, live in (
        ("window", False, True),
        ("window", True, True),
        ("display", False, True),
        ("display", False, False),
    ):
        live_display = kind == "display" and live
        action("screen")
        if writable:
            enable_write()
        action("choose-" + kind)
        page.locator("#display").select_option(kind)
        expect(page.locator("#image img")).to_be_visible()
        action("use-screen")
        expect(share).to_have_text("Start & copy prompt")
        action("share")
        expect(page.locator("#status")).to_have_text("Sharing")
        page.wait_for_function("() => !working")
        if live:
            assert clipboard[-1] == screen_session["prompt"]
            assert clipboard[-1].endswith(screen_writer if writable else screen_url)
            expect(fresh).to_be_visible()
            old_count = len(previews)
            addresses = set()
            for _ in range(2):
                fresh.click()
                page.wait_for_function("() => !working")
                text = clipboard[-1]
                address = prompt_address(text)
                assert screen_writer not in text and "Synthetic" not in text
                assert kind in text and "current" in text
                assert "frame ID" in text and "capture time" in text
                assert re.fullmatch(re.escape(screen_url) + r"/s/[A-Za-z0-9_-]{16}", address)
                addresses.add(address)
            assert len(addresses) == 2 and len(previews) == old_count
            assert screen_writer not in page.content()
            action("copy")
            page.wait_for_function("() => !working")
            assert clipboard[-1] == screen_url
            action("prompt")
            page.wait_for_function("() => !working")
            assert clipboard[-1] == screen_session["prompt"]
            fits()
            capture("display-live" if live_display else "screen-write" if writable else "screen-live")
        else:
            assert clipboard[-1] == screen_session["prompt"]
            assert clipboard[-1].endswith(screen_url)
            action("copy")
            idle()
            assert clipboard[-1] == screen_url
            expect(fresh).to_have_count(0)
        check_tasks(screen_url, screen_writer, "Describe my selection")
        action("stop")
        reset()
        expect(fresh).to_have_count(0)

    # A session writer works with an empty selection and remains active after multiple writes.
    action("files")
    enable_write()
    expect(share).to_have_text("Start & copy prompt")
    fits()
    capture("permission")
    action("share")
    expect(page.locator("#status")).to_have_text("Sharing")
    expect(page.locator("#toast")).to_contain_text("Prompt")
    writer = prompt_url(write=True)
    key = urlsplit(writer).path.rsplit("/", 1)[-1]
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", key) and key not in page.content()
    status, landing = request(writer)
    assert status == 200
    nonce = re.search(r"NONCE: ([A-Za-z0-9_-]{16})(?![A-Za-z0-9_-])", landing.decode())[1]
    assert b"ACCESS WRITE ENABLED" in landing and b"COMPOSE" in landing
    compose_preview(writer, landing, nonce)
    expect(page.locator("#live")).to_contain_text("Read & write")
    expect(page.locator("#subtitle")).not_to_contain_text("terminal")
    expect(fresh).to_have_count(0)
    action("review-note")
    expect(page.locator("#dialog")).to_contain_text("Check Agent Memory or the save receipt first")
    page.locator("#draft").evaluate(
        """(field, text) => {
            const clipboardData = new DataTransfer()
            clipboardData.setData('text/plain', text)
            const event = new ClipboardEvent('paste', {clipboardData, cancelable: true, bubbles: true})
            // Firefox creates an empty transfer for a synthetic paste event.
            // Make the same fixture visible to the listener in all three engines.
            if (event.clipboardData?.getData('text/plain') !== text)
                Object.defineProperty(event, 'clipboardData', {value: clipboardData})
            if (event.clipboardData.getData('text/plain') !== text) throw Error('Missing paste fixture')
            field.dispatchEvent(event)
            if (!event.defaultPrevented) throw Error('A write address reached the draft editor')
        }""",
        writer,
    )
    expect(page.locator("#draft")).to_have_value("")
    expect(page.locator("#error")).to_contain_text("private write address")
    close()
    fail_copy = True
    action("prompt")
    expect(page.locator("#toast")).to_contain_text("Clipboard unavailable")
    expect(page.locator("#dialog")).not_to_be_visible()
    assert key not in page.content()
    fail_copy = False
    action("copy")
    expect(page.locator("#toast")).to_contain_text("Link copied")
    link = clipboard[-1]
    assert writer != link and key not in link
    status, initial = request(link)
    assert status == 200 and key.encode() not in initial and nonce.encode() not in initial
    direct = "Private decision · Budget / 437 euros & 10%."
    suffix = f"/n/{nonce}/b/note/add/{quote(direct, safe='')}"
    assert request(link + suffix)[0] >= 400
    status, response = request(writer + suffix)
    assert status in (200, 201)
    saved = json.loads(response)
    assert saved["saved"] is True and saved["code"] == "NOTE_CREATED"
    assert saved["id"] == "1" and saved["note"] == direct
    assert request(link + "/receipt/" + nonce)[0] >= 400
    status, receipt = request(writer + "/receipt/" + nonce)
    assert status == 200
    proof = json.loads(receipt)
    assert proof["saved"] is True and proof["id"] == saved["id"] and proof["note"] == direct
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", proof["target"]) and proof["target"] == saved["target"]
    assert not any(token in page.content() for token in (nonce, key, proof["target"], proof["next_nonce"]))
    assert proof["target"].encode() not in request(link)[1]
    expect(page.locator("#saved-note")).to_have_text(direct)
    expect(page.locator('[data-do="review-note"]')).to_be_visible()
    assert key not in page.content()
    assert b"Private decision" not in request(link)[1]
    action("prompt")
    expect(page.locator("#toast")).to_contain_text("Prompt")
    assert clipboard[-1].endswith(writer)
    assert re.fullmatch(r"[A-Za-z0-9_-]{16}", saved["next_nonce"]) and saved["next_nonce"] != nonce
    another = "Second authorized note."
    status, body = request(writer + f"/n/{saved['next_nonce']}/b/note/add/" + quote(another, safe=""))
    assert status == 200 and json.loads(body)["note"] == another
    expect(page.locator("#saved-note")).to_have_text(another)
    expect(page.locator("#reads")).to_contain_text("2 writes")
    expect(page.locator("#live")).to_contain_text("Read & write")
    action("copy")
    expect(page.locator("#toast")).to_contain_text("Link copied")
    assert clipboard[-1] == link and key not in page.content()
    assert b"Second authorized note" not in request(link)[1]
    capture("saved-direct")
    action("review-note")
    expect(page.locator("#dialog")).to_contain_text("save receipt")
    page.locator("#draft").fill('{"note":"Separate fallback draft"}')
    action("preview-note")
    expect(page.locator("#reviewed-note")).to_have_text("Separate fallback draft")
    assert "save_note" not in calls
    action("save-note")
    expect(page.locator("#saved-note")).to_have_text("Separate fallback draft")
    expect(page.locator("#reads")).to_contain_text("3 writes")
    expect(page.locator('[data-do="review-note"]')).to_be_visible()
    assert b"Separate fallback" not in request(link)[1]
    action("stop")
    expect(page.locator("#status")).to_have_text("Ready")
    assert request(writer + "/receipt/" + nonce)[0] == 404
    personal_controls()

    action("memory")
    expect(page.locator("#library")).to_contain_text(direct)
    # Only the two GET writes were made via a link. The manually reviewed
    # fallback belongs to the owner even though it used the same share.
    notes = page.locator("#memory-results .memory-row")
    fallback = notes.filter(has_text="Separate fallback draft")
    expect(fallback).to_have_count(1)
    expect(fallback).not_to_contain_text("Created via link")
    page.locator("#memory-kind").select_option("linked")
    expect(notes).to_have_count(2)
    expect(notes.filter(has_text=direct)).to_contain_text("Created via link")
    expect(notes.filter(has_text=another)).to_contain_text("Created via link")
    expect(fallback).to_have_count(0)
    # A note's related action should work without checking or sharing it.
    before_find = len(starts), len(clipboard), calls.count("find_memories")
    notes.filter(has_text=direct).locator("[data-do=related-note]").click()
    idle()
    expect(page.locator(".memory-scope")).to_contain_text("Related memories")
    assert page.evaluate("memoryView.anchor") == saved["id"]
    expect(page.locator("#memory-results input[data-item]:checked")).to_have_count(0)
    personal_controls()
    assert (len(starts), len(clipboard), calls.count("find_memories")) == (
        before_find[0],
        before_find[1],
        before_find[2] + 1,
    )
    action("clear-memory-search")
    expect(page.locator("#memory-kind")).to_have_value("")
    expect(fallback).to_be_visible()
    # Personal edits, versions, pins and archives never stage records.
    active_before = len(starts), len(clipboard)
    archived = "Never share this private travel draft"
    action("new")
    expect(page.locator("#modal-heading")).to_have_text("New memory")
    expect(page.locator('#dialog [data-do="save"]')).to_have_text("Save")
    page.locator("#note-text").fill(archived)
    page.locator("#note-pin").check()
    action("save")
    idle()
    personal_controls()
    expect(notes.first).to_contain_text(archived)
    notes.first.locator("[data-do=pin-memory]").click()
    idle()
    page.locator("#memory-kind").select_option("pinned")
    expect(notes).to_have_count(0)
    page.locator("#memory-kind").select_option("")
    notes.filter(has_text=archived).locator("[data-do=edit]").click()
    expect(page.locator("#modal-heading")).to_have_text("Edit memory")
    page.locator("#note-text").fill(archived + " v2")
    action("save")
    idle()
    notes.filter(has_text=archived + " v2").locator("[data-do=edit]").click()
    action("history")
    expect(page.locator("details.revision pre").first).to_have_text(archived)
    close()
    notes.filter(has_text=archived).locator("[data-do=edit]").click()
    action("archive-memory")
    idle()
    expect(notes.filter(has_text=archived)).to_have_count(0)
    expect(notes).to_have_count(3)
    personal_controls()
    assert active_before == (len(starts), len(clipboard))

    # File and screen picks remain available after cancellation. Neither
    # enters the memory grant. A local filter must not narrow that grant.
    action("files")
    action("pick-files")
    idle()
    pending_file = batches[-1][0]["id"]
    action("screen")
    action("choose-window")
    page.locator("#display").select_option("window")
    expect(page.locator("#image img")).to_be_visible()
    action("use-screen")
    action("memory")
    memory_notice()
    close()
    action("screen")
    expect(page.locator("#workspace .preview")).to_be_visible()
    action("files")
    expect(page.locator(f'#library input[data-item="{pending_file}"]')).to_be_checked()
    action("memory")
    action("tour")
    assert "Review your memories" in finish_tour()
    page.locator("#duration").select_option("3600")
    page.locator("#memory-kind").select_option("linked")
    page.locator("#memory-query").fill("Private decision")
    expect(notes).to_have_count(1)
    expect(notes.first).to_contain_text(direct)
    expect(page.locator("#footer .scope")).to_have_text("All active memories · 3")
    assert active_before == (len(starts), len(clipboard))
    personal = start_memory(3, 3600)
    status, landing = request(personal)
    assert status == 200 and b"PERSONAL MEMORY" in landing
    assert b"SCREEN NOW" not in landing and b"FILES" not in landing
    listing = open_item(personal, landing, "AGENT MEMORY")
    for value in (direct, another, "Separate fallback draft"):
        assert value in unescape(listing.decode())
    assert archived.encode() not in listing and source.name.encode() not in listing
    # Reconnect to an active grant and check that the user never sees a
    # stale mixed selection or an implicit second clipboard handoff.
    before_refresh = len(starts), len(clipboard)
    page.reload()
    expect(page.locator("#status")).to_have_text("Sharing")
    expect(
        page.locator('#live [data-do="reviewer"], #live [data-do="examples"], #live [data-do="copy"]')
    ).to_have_count(0)
    assert before_refresh == (len(starts), len(clipboard))

    def memory_write(key, program, code, value):
        status, response = request(f"{personal}/n/{key}/b/{program}/{quote(value, safe='')}")
        proof = json.loads(response)
        assert status == 200 and proof["saved"] and proof["code"] == code and proof["note"] == value
        status, response = request(f"{personal}/receipt/{key}")
        receipt = json.loads(response)
        assert (
            status == 200 and receipt["saved"] and receipt["id"] == proof["id"] and receipt["note"] == value
        )
        return proof

    detail = open_item(personal, listing, "Read note." + saved["id"])
    key = re.search(rb"NONCE: ([a-zA-Z0-9_-]{16})", detail)[1].decode()
    target = re.search(rb"TARGET note ([a-zA-Z0-9_-]{22})", detail)[1].decode()
    changed = "Budget reviewed from chat"
    updated = memory_write(key, "note/update/" + target, "NOTE_UPDATED", changed)
    assert updated["id"] == saved["id"]
    added = "Remember the travel cutoff"
    created = memory_write(updated["next_nonce"], "note/add", "NOTE_CREATED", added)
    assert created["id"] != saved["id"]
    expect(page.locator("#saved-note")).to_have_text(added)
    expect(page.locator("#live .shared-items")).to_have_text("Memories · 4")
    refreshed = open_item(personal, request(personal)[1], "AGENT MEMORY")
    assert (
        changed.encode() in refreshed and added.encode() in refreshed and archived.encode() not in refreshed
    )
    # A later unverified attempt must not be presented as a fresh success.
    simulate_unverified = True
    expect(page.locator("#live [role=alert]")).to_contain_text(re.compile("not verified", re.I))
    expect(page.locator("#saved-note")).to_have_text(added)
    expect(page.locator("#live .saved h3")).to_contain_text(re.compile("last verified", re.I))
    simulate_unverified = False
    expect(page.locator("#live [role=alert]")).to_have_count(0)
    expect(page.locator('[data-do="handoff-note"]')).to_have_text("Stop & open memory")
    before_handoff = len(starts), len(clipboard)
    action("handoff-note")
    reset()
    assert before_handoff == (len(starts), len(clipboard))
    assert request(personal)[0] == request(f"{personal}/receipt/{key}")[0] == 404
    assert request(personal_sessions[-1]["url"])[0] == 404
    expect(notes.filter(has_text=added)).to_have_count(1)
    expect(notes.filter(has_text=changed)).to_have_count(1)
    expect(notes.filter(has_text=archived)).to_have_count(0)
    action("archived")
    expect(page.locator("#dialog")).to_contain_text(archived)
    action("restore-archived")
    idle()
    expect(notes.filter(has_text=archived)).to_have_count(1)
    personal_controls()
    action("recent")
    expect(page.locator('#dialog [data-do="reuse"]')).to_have_count(0)
    close()
    action("files")
    expect(opt_in).not_to_be_checked()
    expect(page.locator("#library input[data-item]")).to_have_count(0)

    def project_form(cmd, name):
        action(cmd)
        if cmd == "new-project" and active_project is None:
            page.locator("#project-name").fill("../not-a-folder")
            action("save-project")
            expect(page.locator("#error")).to_be_visible()
            assert active_project is None and armed is None
        page.locator("#project-name").fill(name)
        action("save-project")
        expect(page.locator("#project-select option:checked")).to_have_text(name)
        page.wait_for_function("() => !working")
        return page.locator("#project-select").input_value()

    # Granular note access lives in projects, including mixed selections.
    action("projects")
    library_id = project_form("new-project", "Library")
    staged_note = "Fjord – Check the totals. <b>Plain text</b>"
    action("new")
    page.locator("#note-text").fill(staged_note)
    action("save")
    expect(page.locator("#memory-results .list")).to_contain_text("<b>Plain text</b>")
    expect(page.locator('#library input[data-kind="memory"]:checked')).to_have_count(1)
    expect(page.locator('[data-do="share-here"]')).to_have_count(0)
    expect(share).to_be_enabled()
    action("uploads")
    action("import-files")
    expect(page.locator(".list")).to_contain_text(source.name)
    source.write_text("Later revision", encoding="utf-8")
    capture("selection")
    action("review")
    expect(page.locator("#dialog")).to_contain_text("<b>Plain text</b>")
    expect(page.locator("#dialog")).to_contain_text(source.name)
    close()
    action("share")
    expect(page.locator("#status")).to_have_text("Sharing")
    expect(page.locator("#toast")).to_contain_text("Prompt and link copied")
    link = prompt_url()
    assert b"Fjord" in request(link)[1]
    action("prompt")
    expect(page.locator("#toast")).to_contain_text("Prompt")
    assert clipboard[-1].endswith(link) and clipboard[-1] != link
    assert "NONCE:" not in clipboard[-1]
    fits()
    capture("live")
    # Reload the view while the same worker still holds the grant. The
    # header and scope must survive without reissuing or copying the link.
    before_reload = len(starts), len(clipboard)
    page.reload()
    expect(page.locator("#status")).to_have_text("Sharing")
    expect(page.locator("#live .shared-items")).to_contain_text("Agent Memory · 1")
    expect(page.locator("#live .shared-items")).to_contain_text("Infinite Uploads · 1")
    assert before_reload == (len(starts), len(clipboard)) and request(link)[0] == 200
    action("review-note")
    page.locator("#draft").fill('{"note":"text","run":"extra field"}')
    action("preview-note")
    expect(page.locator("#error")).to_be_visible()
    assert calls.count("save_note") == 1
    page.locator("#draft").fill("Only a draft")
    action("preview-note")
    expect(page.locator("#reviewed-note")).to_have_text("Only a draft")
    action("revise-note")
    expect(page.locator("#draft")).to_have_value("Only a draft")
    revised = "Final amount · 437 euros.\n<em>Keep this private.</em>"
    page.locator("#draft").fill(json.dumps({"note": revised}, ensure_ascii=False))
    action("preview-note")
    expect(page.locator("#reviewed-note")).to_have_text(revised)
    assert not page.locator("#reviewed-note em").count() and calls.count("save_note") == 1
    capture("review-note")
    action("save-note")
    expect(page.locator("#saved-note")).to_have_text(revised)
    assert calls.count("save_note") == 2
    assert b"Final amount" not in request(link)[1]
    action("stop")
    reset()
    action("projects")
    expect(page.locator("#library")).to_contain_text("Final amount")
    expect(page.locator('#library input[data-kind="memory"]:checked')).to_have_count(0)

    def stage_note():
        action("projects")
        if active_project is None:
            page.locator("#project-select").select_option(library_id)
            idle()
        row = page.locator('#library .line[data-kind="memory"]').filter(has_text=staged_note)
        row.get_by_role("checkbox").check()
        expect(share).to_be_enabled()

    def launch(cmd, *, files=(), memories=(), screen=None, duration=1800):
        copies, previous = len(clipboard), len(starts)
        action(cmd)
        expect(page.locator("#status")).to_have_text("Sharing")
        idle()
        assert len(starts) == previous + 1 and len(clipboard) == copies + 1
        expected = starts[-1]
        assert sorted(expected.get("files", [])) == sorted(files)
        assert sorted(expected.get("memories", [])) == sorted(memories)
        assert expected.get("screen") == screen and not expected.get("write")
        assert not expected.get("collaborate")
        expect(page.locator("#dialog")).to_be_hidden()
        if screen:
            assert expected["ttl"] == 300 and clipboard[-1].endswith(screen_url)
            return None
        assert expected["ttl"] == duration
        url = prompt_url()
        status, body = request(url)
        assert status == 200 and changed.encode() not in body
        assert (b"AGENT MEMORY" in body) == bool(memories)
        assert (b"FILES" in body) == bool(files)
        return url, body

    def checked(kind):
        return page.locator(f'#library input[data-kind="{kind}"][data-item]:checked').evaluate_all(
            "(items) => items.map(item => item.dataset.item)"
        )

    def check_directories(url, body, folder):
        listing = open_item(url, body, "FILES")
        for suffix, team in (("", "North"), (" (2)", "South")):
            directory = open_item(url, listing, f"DIR {folder}{suffix}/")
            item = open_item(url, directory, "FILE plan.txt")
            assert open_item(url, item, "DOWNLOAD") == f"Team {team}".encode()

    # A project's direct action excludes an unrelated temporary file.
    action("files")
    action("pick-files")
    idle()
    expect(page.locator('#library input[data-kind="files"]:checked')).to_have_count(1)
    action("projects")
    action("new")
    page.locator("#note-text").fill("Library draft")
    action("save")
    draft = page.locator('#library .line[data-kind="memory"]').filter(has_text="Library draft")
    draft.locator('[data-do="edit"]').click()
    page.locator("#note-text").fill("Library final")
    action("save")
    expect(page.locator("#memory-results .list")).to_contain_text("Library final")
    chosen_notes = checked("memory")
    assert len(chosen_notes) == 1
    _, body = launch("share-here", memories=chosen_notes)
    assert b"Library final" in body and b"Library draft" not in body
    stop()

    # A reusable selection restores checked IDs without issuing a link or restoring write access.
    before = len(starts), len(clipboard)
    enable_write()
    action("recent")
    expect(page.locator("#dialog")).to_contain_text("Library final")
    page.locator('#dialog [data-do="reuse"]').filter(has_text="Library final").click()
    expect(opt_in).not_to_be_checked()
    idle()
    assert checked("memory") == chosen_notes
    assert before == (len(starts), len(clipboard))
    action("recent")
    action("forget-recent")
    expect(page.locator('#dialog [data-do="reuse"]')).to_have_count(0)
    close()
    page.locator('#library input[data-kind="memory"]:checked').uncheck()
    reset()

    # A cancelled native picker must keep the staged selection and never start or copy a link.
    stage_note()
    # An intentional write choice and the selected record must survive replay
    # in any section. A walkthrough cannot issue a grant or run a command.
    selected_ids = checked("memory")
    assert len(selected_ids) == 1
    enable_write()
    idle()
    before_replay = len(calls), len(clipboard), len(pick_requests)
    for section, title in sections.items():
        action(section)
        idle()
        expect(coach).to_be_hidden()
        page.locator("#tour-replay").click()
        expect(heading).to_have_text(title)
        page.keyboard.press("Escape")
        expect(coach).to_be_hidden()
        if section == "devices":
            expect(opt_in).to_have_count(0)
            action("projects")
        expect(opt_in).to_be_checked()
    action("projects")
    idle()
    assert before_replay == (len(calls), len(clipboard), len(pick_requests))
    assert checked("memory") == selected_ids
    opt_in.uncheck()
    idle()
    picked_files, picked_folders = [], []
    before = len(starts), len(clipboard), len(batches)
    for cmd in ("quick-files", "quick-folders"):
        quick(cmd.removeprefix("quick-"))
        idle()
        expect(page.locator("#status")).to_have_text("Ready")
        expect(share).to_be_enabled()
        assert before == (len(starts), len(clipboard), len(batches))
        assert pick_requests[-1] == ("pick_" + cmd.partition("-")[2], True, [])
    empty = home / "No files"
    empty.mkdir()
    picked_folders = [empty]
    quick("folders")
    idle()
    assert before == (len(starts), len(clipboard), len(batches))
    expect(share).to_be_enabled()

    # Re-picking an existing file in a fresh batch must omit its unpicked neighbour.
    picked_files = documents("Staged")
    action("files")
    action("pick-files")
    idle()
    assert pick_requests[-1] == ("pick_files", False, list(map(str, picked_files)))
    first_staged, other_staged = batches[-1]
    picked_files = [picked_files[0], documents("Quick")[0]]
    # Discard new temporary references on failure, but keep both staged originals,
    # including the one reused by the failed quick batch.
    previous_copies = len(clipboard)
    fail_start = True
    quick("files")
    expect(page.locator("#toast")).to_contain_text("Synthetic connection failed")
    idle()
    assert len(clipboard) == previous_copies
    assert batches[-1][0]["id"] == first_staged["id"] and len(batches[-1]) == 2
    action("files")
    expect(page.locator('#library input[data-kind="files"]')).to_have_count(2)
    assert sorted(checked("files")) == sorted([first_staged["id"], other_staged["id"]])
    expect(page.locator("#library")).not_to_contain_text(picked_files[1].name)
    capture("files-preserved-after-failure")
    action("review")
    for selected_name in (first_staged["name"], other_staged["name"], staged_note):
        expect(page.locator("#dialog")).to_contain_text(selected_name)
    expect(page.locator("#dialog")).not_to_contain_text(picked_files[1].name)
    close()
    fail_start = False
    previous = len(pick_requests), len(starts), len(clipboard)
    quick("files")
    expect(page.locator("#status")).to_have_text("Sharing")
    idle()
    assert tuple(n + 1 for n in previous) == (len(pick_requests), len(starts), len(clipboard))
    assert pick_requests[-1] == ("pick_files", True, list(map(str, picked_files)))
    assert len(batches[-1]) == 2 and batches[-1][0]["id"] == first_staged["id"]
    assert starts[-1]["files"] == [item["id"] for item in batches[-1]]
    assert other_staged["id"] not in starts[-1]["files"] and not starts[-1].get("memories")
    url = prompt_url()
    listing = open_item(url, request(url)[1], "FILES")
    assert other_staged["name"].encode() not in listing
    for item in picked_files:
        assert item.read_bytes() in open_item(url, listing, "FILE " + item.name)
    stop()
    no_temporary_files("Staged", "Quick", screenshot="files-after-stop")

    # Two picked roots with the same basename must remain navigable as separate folders.
    stage_note()
    action("screen")
    action("choose-window")
    page.locator("#display").select_option("window")
    expect(page.locator("#image img")).to_be_visible()
    action("use-screen")
    expect(page.locator("#duration")).to_be_disabled()
    picked_folders = directories("Archive")
    count = len(pick_requests)
    quick("folders")
    expect(page.locator("#status")).to_have_text("Sharing")
    idle()
    assert len(pick_requests) == count + 1
    assert pick_requests[-1] == ("pick_folders", True, list(map(str, picked_folders)))
    assert [item["name"] for item in batches[-1]] == ["Archive/plan.txt", "Archive (2)/plan.txt"]
    assert starts[-1]["files"] == [item["id"] for item in batches[-1]]
    assert not starts[-1].get("memories") and not starts[-1].get("screen")
    url = prompt_url()
    root = request(url)[1]
    assert b"AGENT MEMORY" not in root and b"SCREEN NOW" not in root
    check_directories(url, root, "Archive")
    stop()
    no_temporary_files("Archive", "plan.txt")

    # Both libraries can accumulate several files and folders before sharing their own scope.
    for category, prefix, label in (("files", "pick", "Field"), ("uploads", "import", "Copy")):
        stage_note()
        picked_files = documents(label)
        picked_folders = directories(label)
        action(category)
        expect(page.locator("#library input[data-item]:checked")).to_have_count(0)
        expect(page.locator('[data-do="share-here"]')).to_have_count(0)
        before = len(starts), len(clipboard)
        action(prefix + "-files")
        idle()
        assert pick_requests[-1] == ("pick_files", False, list(map(str, picked_files)))
        ids = [row["id"] for row in batches[-1]]
        action(prefix + "-folder")
        idle()
        assert pick_requests[-1] == ("pick_folders", False, list(map(str, picked_folders)))
        ids.extend(row["id"] for row in batches[-1])
        assert len(ids) == len(set(ids)) == 4 and sorted(checked(category)) == sorted(ids)
        # Changing the file view must retain exactly the staged items. Range
        # selection affects only this library, leaving the staged note intact.
        panel = page.locator(f'#library .file-browser[data-browser="{category}"]')
        expect(panel).to_have_attribute("data-view", "grid")
        # Older library copies must remain outside the selected range.
        boxes = panel.locator(",".join(f'input[data-item="{i}"]' for i in ids))
        expect(boxes).to_have_count(4)
        for mode in ("list", "grid"):
            switch = panel.locator(f'[data-file-view="{mode}"]')
            switch.click()
            expect(switch).to_have_attribute("aria-pressed", "true")
            expect(panel).to_have_attribute("data-view", mode)
            assert sorted(checked(category)) == sorted(ids)
            boxes.first.click()
            boxes.last.click(modifiers=["Shift"])
            assert not checked(category)
            expect(page.locator('#footer [data-do="review"]')).to_have_text("1 selected")
            boxes.first.click()
            boxes.last.click(modifiers=["Shift"])
            assert sorted(checked(category)) == sorted(ids)
        expect(page.locator('#footer [data-do="review"]')).to_have_text("5 selected")
        expect(page.locator('#footer [data-do="share-here"]')).to_contain_text("(4)")
        assert before == (len(starts), len(clipboard))
        duration = 900 if category == "files" else 3600
        page.locator("#duration").select_option(str(duration))
        expect(page.locator("#duration")).to_have_value(str(duration))
        fits()
        capture(category + "-batch")
        old = picked_files[0].read_bytes()
        if category == "uploads":
            picked_files[0].write_bytes(b"Later revision")
        url, root = launch("share-here", files=ids, duration=duration)
        check_directories(url, root, label)
        listing = open_item(url, root, "FILES")
        assert old in open_item(url, listing, "FILE " + picked_files[0].name)
        stop()
        page.locator("#duration").select_option("1800")
        no_temporary_files(label)

    # The direct screen button shares just the selected source, even with a staged note.
    stage_note()
    action("screen")
    action("choose-window")
    expect(page.locator('[data-do="share-screen"]')).to_be_disabled()
    page.locator("#display").select_option("window")
    expect(page.locator("#image img")).to_be_visible()
    launch("share-screen", screen="window")
    assert clipboard[-1] == screen_session["prompt"]
    stop()

    # Press Escape before native selection returns and again while registration
    # is in flight. Reload to verify the worker has also discarded temporary references.
    before = len(starts), len(clipboard)
    for late in ("pick_files", "select_files", "add_uploads"):
        picked_files = documents("Late " + late)
        importing = late == "add_uploads"
        count = len(batches)
        action("uploads" if importing else "files")
        page.evaluate("stage => { window.completeSelection = null; window.delaySelection = stage }", late)
        action("import-files" if importing else "pick-files")
        page.wait_for_function("() => !!window.completeSelection")
        page.keyboard.press("Escape")
        expect(page.locator("#dialog")).not_to_be_visible()
        page.evaluate("window.delaySelection = false; window.completeSelection()")
        idle()
        assert len(batches) == count + int(late != "pick_files")
        reset()
        if importing:
            action("uploads")
            expect(page.locator("#library")).to_contain_text(picked_files[0].name)
            assert not checked("uploads")
        page.reload()
        reset()
        no_temporary_files("Late")
        assert before == (len(starts), len(clipboard))

    # In contrast, an intentional staged selection survives a second picker cancellation
    # and a round trip through review. Only the checked IDs may enter the mixed grant.
    picked_files = documents("Combined")
    action("files")
    action("pick-files")
    idle()
    keep, omit = batches[-1]
    page.locator(f'#library input[data-item="{omit["id"]}"]').uncheck()
    picked_folders = []
    action("pick-folder")
    idle()
    assert checked("files") == [keep["id"]]
    action("projects")
    action("files")
    assert checked("files") == [keep["id"]]
    action("projects")
    page.locator(f'#library input[data-item="{chosen_notes[0]}"]').check()
    action("uploads")
    copy = page.locator('#library .line[data-kind="uploads"]').filter(has_text="Copy alpha.txt")
    copy.get_by_role("checkbox").check()
    (uploaded,) = checked("uploads")
    for _ in range(2):
        action("review")
        for name in (keep["name"], "Library final", "Copy alpha.txt"):
            expect(page.locator("#dialog")).to_contain_text(name)
        for name in (omit["name"], "Staged", "Late", "Archive/", "Hosted"):
            expect(page.locator("#dialog")).not_to_contain_text(name)
        close()
    assert (len(starts), len(clipboard)) == before
    capture("mixed-selection")
    url, root = launch("share", files=[keep["id"], uploaded], memories=chosen_notes)
    assert b"Library final" in root
    listing = open_item(url, root, "FILES")
    assert omit["name"].encode() not in listing and b"Late" not in listing
    assert picked_files[0].read_bytes() in open_item(url, listing, "FILE " + keep["name"])
    assert b"Test content for Copy alpha.txt" in open_item(url, listing, "FILE Copy alpha.txt")
    stop()
    assert request(url)[0] == 404
    page.reload()
    reset()
    no_temporary_files("Combined", "Late")
    action("uploads")
    expect(page.locator("#library")).to_contain_text("Copy alpha.txt")
    assert not checked("uploads")
    action("projects")
    expect(page.locator("#library")).to_contain_text("Library final")
    assert not checked("memory")

    # A project switch must clear every previous selection, including write permission.
    picked_files = [source]
    action("files")
    action("pick-files")
    idle()
    # This original and the existing uploaded copy must remain distinct.
    expect(page.locator("#controls")).to_contain_text(source.stem + " (2)" + source.suffix)
    enable_write()
    action("projects")
    # Reopening Projects must not launch a second automatic tour. The manual
    # version can explain project creation without opening its dialog.
    idle()
    expect(coach).to_be_hidden()
    before_project_tour = len(calls)
    page.locator("#tour-replay").click()
    expect(heading).to_have_text("Projects")
    assert "Choose a project" in finish_tour()
    expect(page.locator('#sources [data-do="projects"]')).to_have_attribute("aria-current", "page")
    expect(page.locator("#dialog")).to_be_hidden()
    expect(opt_in).to_be_checked()
    assert len(calls) == before_project_tour and active_project["id"] == library_id

    first = project_form("new-project", "Fjord")
    expect(opt_in).not_to_be_checked()
    expect(share).to_be_disabled()
    expect(page.locator("#project-drop")).to_be_visible()
    assert armed == first and active_project["id"] == first
    capture("project-empty")
    pending = "a" * 32
    page.evaluate(
        """token=>window.dispatchEvent(new CustomEvent('project-drop',{detail:{token,count:1}}))""", pending
    )
    expect(page.locator("#library")).to_contain_text(dropped.name)
    page.wait_for_function("() => !working")
    assert pending is None and calls.count("project_drop") == 1
    assert str(dropped) not in page.content()
    dropped.write_text("Later private change", encoding="utf-8")
    assert project_form("rename-project", "Fjord & Coast") == first
    action("new")
    project_note = "Approve the revised Fjord budget."
    page.locator("#note-text").fill(project_note)
    action("save")
    expect(page.locator("#project-drop")).to_be_visible()
    expect(page.locator('[data-do="share-here"]')).to_have_count(0)
    expect(share).to_be_enabled()
    expect(page.locator("#library")).to_contain_text(project_note)
    expect(page.locator("#library")).not_to_contain_text(changed)
    second = project_form("new-project", "North")
    assert first != second and armed == second
    expect(page.locator("#library")).not_to_contain_text(project_note)
    expect(page.locator("#library")).not_to_contain_text(dropped.name)
    page.locator("#project-select").select_option(first)
    expect(page.locator("#library")).to_contain_text(project_note)
    expect(page.locator("#library")).to_contain_text(dropped.name)
    page.wait_for_function("() => !working")
    assert armed == first
    for category in ("memory", "uploads"):
        chosen = page.locator(f'#library input[data-kind="{category}"][data-item]')
        expect(chosen).to_have_count(1)
        expect(chosen).not_to_be_checked()
        chosen.check()
    fits()
    capture("projects")
    project_notes, project_copies = checked("memory"), checked("uploads")
    assert len(project_notes) == len(project_copies) == 1
    before_project_tour = len(starts), len(clipboard), calls.count("project_drop")
    page.locator("#tour-replay").click()
    assert finish_tour() == ["Projects", "Choose a project", "Project files", "Start & copy prompt"]
    expect(page.locator("#project-select")).to_have_value(first)
    assert checked("memory") == project_notes and checked("uploads") == project_copies
    assert before_project_tour == (len(starts), len(clipboard), calls.count("project_drop"))
    action("uploads")
    page.evaluate(
        """token=>window.dispatchEvent(new CustomEvent('project-drop',{detail:{token,count:1}}))""", "a" * 32
    )
    assert calls.count("project_drop") == 1
    expect(share).to_be_enabled()
    action("review")
    expect(page.locator("#dialog")).to_contain_text(project_note)
    expect(page.locator("#dialog")).to_contain_text(dropped.name)
    close()
    # A project may share its own notes and uploads together. External selections stay out.
    picked_files = documents("Outside")
    action("files")
    action("pick-files")
    idle()
    assert len(checked("files")) == 2
    action("projects")
    expect(page.locator("#project-drop")).to_be_visible()
    project_url, project_root = launch("share-here", files=project_copies, memories=project_notes)
    assert project_note.encode() in project_root and changed.encode() not in project_root
    assert "Fjord & Coast" in unescape(project_root.decode()) and first.encode() not in project_root
    project_listing = open_item(project_url, project_root, "FILES")
    assert b"Outside " not in project_listing
    copy = open_item(project_url, project_listing, "FILE " + dropped.name)
    assert b"Approved project copy" in copy and b"Later private change" not in copy
    assert open_item(project_url, copy, "DOWNLOAD") == b"Approved project copy"
    assert not armed
    capture("project-live")
    stop()
    # A new session requires a fresh selection, even inside the same project.
    action("projects")
    expect(page.locator("#project-drop")).to_be_visible()
    expect(page.locator("#library input[data-item]:checked")).to_have_count(0)
    for kind in ("memory", "uploads"):
        page.locator(f'#library input[data-kind="{kind}"][data-item]').check()
    # Collaboration is a separate choice.
    expect(page.locator('[data-do="collaborate"]:visible')).to_have_count(0)
    enable_write()
    before = len(clipboard)
    action("collaborate")
    expect(page.locator('[data-do="start-collaboration"]')).to_be_visible()
    capture("collaboration-confirm")
    close()
    assert not collaboration_requests and len(clipboard) == before
    action("collaborate")
    action("start-collaboration")
    expect(page.locator("#status")).to_have_text("Sharing")
    page.wait_for_function("() => !working")
    assert len(collaboration_requests) == 1 and collaboration_requests[0]["project_id"] == first
    editor_prompt = clipboard[-1]
    editor = prompt_url(write=True)
    assert "editor" in editor_prompt and project_note not in editor_prompt
    editor_key = editor.rsplit("/", 1)[1]
    assert editor_key not in page.content()
    action("reviewer")
    page.wait_for_function("() => !working")
    reviewer_prompt = clipboard[-1]
    reviewer = prompt_url()
    assert editor_key not in reviewer_prompt and "reviewer" in reviewer_prompt
    action("copy")
    page.wait_for_function("() => !working")
    assert clipboard[-1] == reviewer
    action("prompt")
    page.wait_for_function("() => !working")
    assert clipboard[-1] == editor_prompt and editor_key not in page.content()
    expect(page.locator("#live .shared-items")).to_contain_text("Agent Memory · 1")
    fits()
    capture("collaboration-live")
    collaboration_tabs(engine, editor, reviewer, project_note, changed)
    expect(page.locator("#saved-note")).to_have_text("Fjord")
    expect(page.locator("#reads")).to_contain_text("1 write")
    expect(page.locator("#live .shared-items")).to_contain_text("Agent Memory · 2")
    fits()
    capture("collaboration-saved")
    check_tasks(
        reviewer, editor, "Continue a project", "Check for changes of plan", "Summarize the documents"
    )
    previous_count = len(starts)
    action("handoff-note")
    idle()
    expect(page.locator("#status")).to_have_text("Ready")
    expect(opt_in).not_to_be_checked()
    assert len(starts) == previous_count
    assert len(checked("memory")) == 1 and not checked("uploads")
    assert request(editor)[0] == request(reviewer)[0] == 404
    next_chat, handoff = launch(
        "share",
        memories=checked("memory"),
        duration=int(page.locator("#duration").input_value()),
    )
    assert "Fjord" in handoff.decode() and project_note not in handoff.decode()
    assert "WRITE ENABLED" not in handoff.decode() and editor_key not in handoff.decode()
    assert next_chat not in (editor, reviewer)
    stop()
    assert request(editor)[0] == request(reviewer)[0] == 404
    enable_write()
    action("projects")
    expect(page.locator('#library input[data-kind="memory"]')).to_have_count(2)
    expect(page.locator("#library input[data-item]:checked")).to_have_count(0)
    action("memory")
    expect(page.locator("#library")).to_contain_text(changed)
    expect(page.locator("#library")).not_to_contain_text(project_note)
    personal_controls()
    assert active_project is None and armed is None and files_armed

    # Standalone diagnostics are a separate, read-only choice even with Allow write checked.
    action("terminal")
    expect(opt_in).not_to_be_checked()
    enable_write()
    expect(page.locator("#library")).to_contain_text(re.compile("process names", re.I))
    assert terminal_requests == []
    capture("terminal-confirm")
    action("memory")
    assert terminal_requests == []
    action("terminal")
    action("start-terminal")
    expect(page.locator("#status")).to_have_text("Sharing")
    expect(page.locator("#live")).to_contain_text("Read only")
    expect(page.locator("#subtitle")).to_contain_text("system metrics and process names")
    expect(page.locator('[data-do="review-note"]')).to_have_count(0)
    expect(fresh).to_have_count(0)
    page.wait_for_function("() => !working")
    assert terminal_requests == [{"terminal": True, "ttl": 300}]
    assert clipboard[-1].endswith(terminal_url) and clipboard[-1] != terminal_url
    check_tasks(terminal_url, terminal_writer, "Check a slow computer", "Compare three measurements")
    expect(page.locator("#activity li")).to_have_text(["Diagnostics · CPU"])
    action("copy")
    page.wait_for_function("() => !working")
    assert clipboard[-1] == terminal_url
    fits()
    capture("terminal-live")
    action("stop")
    expect(page.locator("#status")).to_have_text("Ready")
    personal_controls()
    assert terminal is None

    # Only the native folder choice can add a folder. A cancelled pick starts nothing.
    cancel_folder = True
    action("terminal")
    action("terminal-folder")
    page.wait_for_function("() => !working")
    assert native.count("pick_folder") == 1 and len(terminal_requests) == 1
    expect(page.locator("#dialog")).to_be_hidden()
    cancel_folder = False
    for writable in (False, True):
        action("terminal")
        if writable:
            enable_write()
        action("terminal-folder")
        expect(page.locator("#status")).to_have_text("Sharing")
        page.wait_for_function("() => !working")
        expected = {"terminal": True, "ttl": 300, "folder": str(terminal_folder)}
        if writable:
            expected["write"] = True
        assert terminal_requests[-1] == expected and pending_folder is None
        assert clipboard[-1] == terminal["prompt"] and clipboard[-1].endswith(
            terminal_writer if writable else terminal_url
        )
        assert terminal_writer not in page.content() and str(terminal_folder) not in page.content()
        expect(page.locator("#live")).to_contain_text("Read & write" if writable else "Read only")
        expect(page.locator('[data-do="review-note"]')).to_have_count(0)
        expect(page.locator('[data-do="reviewer"]')).to_have_count(0)
        check_tasks(
            terminal_url,
            terminal_writer,
            "Find duplicates",
            "Explain disk usage",
            "Check a spreadsheet",
            "Read a PDF or ZIP",
        )
        action("copy")
        page.wait_for_function("() => !working")
        assert clipboard[-1] == terminal_url
        expect(page.locator("#activity li")).to_have_text(["Terminal · files"])
        capture("terminal-folder-write" if writable else "terminal-folder-read")
        action("stop")
        expect(page.locator("#status")).to_have_text("Ready")
        personal_controls()
        assert terminal is None

    # The computer request is intercepted above the pipe and has only a native confirmation.
    before = len(clipboard)
    action("computer")
    expect(opt_in).not_to_be_checked()
    enable_write()
    action("start-computer")
    expect(page.locator("#toast")).to_contain_text("Sharing cancelled")
    expect(page.locator("#dialog")).not_to_be_visible()
    expect(opt_in).to_be_checked()
    assert computer is None and len(clipboard) == before
    assert computer_requests[-1] == {"computer": True, "ttl": 300, "write": True}
    confirmation = "error"
    action("computer")
    action("start-computer")
    expect(page.locator("#toast")).to_contain_text("Synthetic relay unavailable")
    assert computer is None and len(clipboard) == before

    confirmation = "accept"
    action("computer")
    action("start-computer")
    expect(page.locator("#title")).to_have_text("Computer access is on")
    expect(page.locator("#subtitle")).to_contain_text("browse and search")
    expect(page.locator("#live")).to_contain_text("Live files · Read & write")
    expect(fresh).to_have_count(0)
    expect(page.locator('[data-do="review-note"]')).to_be_visible()
    expect(opt_in).to_be_hidden()
    expect(page.locator('[data-do="computer"]:visible,[data-do="terminal"]:visible')).to_have_count(0)
    expect(page.locator("#activity li")).to_have_text(activity)
    expect(page.locator("#activity private")).to_have_count(0)
    expect(page.locator("#reads")).to_contain_text("4 writes")
    expect(page.locator("#saved-note")).to_have_text("Synthetic latest note")
    assert clipboard[-1].endswith(computer_writer)
    assert computer_writer not in page.content()
    check_tasks(computer_url, computer_writer, "List my Desktop", "Show available locations")
    action("copy")
    expect(page.locator("#toast")).to_contain_text("Link copied")
    assert clipboard[-1] == computer_url
    action("prompt")
    expect(page.locator("#toast")).to_contain_text("Prompt")
    assert clipboard[-1].endswith(computer_writer)
    assert all(value not in clipboard[-1] for value in activity)
    fits()
    capture("computer-live")
    action("stop")
    expect(page.locator("#status")).to_have_text("Ready")
    personal_controls()
    expect(page.locator("#activity")).to_have_count(0)
    assert computer is None

    stage_note()
    action("computer")
    action("start-computer")
    expect(page.locator("#status")).to_have_text("Sharing")
    expect(page.locator("#live")).to_contain_text("Live files · Read only")
    expect(page.locator('[data-do="review-note"],[data-do="save-note"]')).to_have_count(0)
    expect(page.locator("#subtitle")).to_contain_text("browse and search")
    expect(page.locator("#activity li")).to_have_text(activity)
    expect(page.locator("#toast")).to_contain_text("Prompt")
    assert clipboard[-1].endswith(computer_url) and clipboard[-1] != computer_url
    assert computer_requests[-1] == {"computer": True, "ttl": 300}
    capture("computer-read-only")
    confirmation = "expire"
    reset()
    expect(page.locator("#activity")).to_have_count(0)
    assert computer is None
    action("projects")
    expect(page.locator("#project-select")).to_have_value(library_id)
    expect(page.locator('#library input[data-kind="memory"]:checked')).to_have_count(0)
    # Pin, retrieve by meaning, preserve local versions and review a text-only handoff.
    template = "Travel expenses and taxi receipts"
    revised = "Travel expenses approved for €437"
    action("new")
    page.locator("#note-text").fill(template)
    page.locator("#note-kind").select_option("decision")
    page.locator("#note-pin").check()
    capture("memory-new")
    action("save")
    idle()
    row = page.locator("#memory-results .line").filter(has_text=template)
    expect(row).to_have_count(1)
    expect(row.get_by_role("button", name="Unpin note", exact=True)).to_be_visible()
    row.locator('[data-do="edit"]').click()
    page.locator("#note-text").fill(revised)
    action("save")
    idle()
    search = page.locator("#memory-query")
    search.fill("Reisekosten")
    action("find-memory")
    idle()
    expect(page.locator("#memory-results")).to_contain_text("similar meaning")
    expect(page.locator("#memory-results")).to_contain_text(revised)
    capture("memory-search")
    action("copy-memory")
    idle()
    assert revised in clipboard[-1] and template not in clipboard[-1] and "http" not in clipboard[-1]
    assert "decision" in clipboard[-1] and "Personal-only" not in clipboard[-1]
    expect(page.locator("#status")).to_have_text("Ready")
    page.locator("#memory-results .line").filter(has_text=revised).locator("[data-do=edit]").click()
    action("history")
    page.locator("details.revision summary").first.click()
    expect(page.locator("details.revision pre").first).to_have_text(template)
    capture("memory-versions")
    action("restore-version")
    expect(page.locator("#note-text")).to_have_value(template)
    action("archive-memory")
    idle()
    expect(page.locator("#memory-results")).not_to_contain_text(template)
    assert not checked("memory")
    action("archived")
    expect(page.locator("#dialog")).to_contain_text(template)
    expect(page.locator("#dialog [data-do=share-here]")).to_have_count(0)
    action("restore-archived")
    idle()
    expect(row).to_have_count(1)
    expect(row.get_by_role("checkbox")).not_to_be_checked()
    row.locator("[data-do=pin-memory]").click()
    idle()
    page.locator("#memory-kind").select_option("pinned")
    page.locator('#memory-results [data-do="toggle-all"]').click()
    idle()
    assert len(checked("memory")) == 1
    page.locator("#memory-kind").select_option("preference")
    expect(page.locator(".also-selected")).to_contain_text("1")
    page.locator("#memory-kind").select_option("")
    fits()
    capture("agent-memory")
    selected_ids = checked("memory")
    action("find-memory")
    idle()
    expect(page.locator(".memory-scope")).to_contain_text("Related to note." + selected_ids[0])
    assert checked("memory") == selected_ids
    fits()
    capture("memory-by-note")
    action("clear-memory-search")
    expect(page.locator(".memory-scope")).to_have_count(0)
    assert checked("memory") == selected_ids
    _, content = launch("share", memories=selected_ids, duration=int(page.locator("#duration").input_value()))
    assert template.encode() in content and revised.encode() not in content
    action("examples")
    expect(page.locator("#dialog")).to_contain_text("Continue a project")
    capture("example-prompts")
    close()
    stop()
    action("memory")
    personal_controls()
    expect(page.locator("#library")).not_to_contain_text(template)
    expect(page.locator("#library")).to_contain_text(added)
    assert not errors, errors
    print(
        "Freebotter UI · guided onboarding, contextual help, optional sample, compact commands, quick batches, "
        "scoped shares, projects, drops, notes, synthetic screens, computer, terminal, activity and expiry OK"
    )


def verify_note_navigation(engine, worker):
    """Exercise real browser navigation, including the sandbox's fetch metadata."""

    def command(action, **payload):
        worker.stdin.write(json.dumps({"action": action, "payload": payload}) + "\n")
        worker.stdin.flush()
        answer = json.loads(worker.stdout.readline())
        assert answer["ok"]
        return answer["result"]

    assert command("set_relay", relay="local") == "local"
    before = command("state")["memories"]
    session = command("start", write=True, ttl=300)
    base = prompt_address(session["prompt"], write=True)
    assert base.startswith("http://127.0.0.1:")
    reader = engine.new_page()
    reader.set_default_timeout(5000)
    reader.route(
        "**/*", lambda route: route.continue_() if route.request.url.startswith(base) else route.abort()
    )
    try:
        reader.goto(base)
        for label in (
            "COMPOSE",
            "CUSTOM WORD",
            *("LETTER " + c for c in "Erfolg"),
            "PREVIEW EXACT",
            "SAVE NOTE",
        ):
            reader.get_by_role("link", name=re.compile("^" + re.escape(label) + "( · |$)")).first.click()
        assert command("state")["memories"] == before
        confirm = reader.get_by_role("link", name="CONFIRM SAVE", exact=True)
        url = confirm.get_attribute("href")
        assert url.startswith(base + "/write/")
        confirm.click()
        expect(reader.locator("pre")).to_contain_text("SAVED AND VERIFIED")
        reader.get_by_role("link", name="RECEIPT", exact=True).click()
        receipt = json.loads(reader.inner_text("body"))
        assert receipt["saved"] and receipt["code"] == "RECEIPT" and receipt["note"] == "Erfolg"
        reader.goto(url)
        assert command("state")["memories"] == [{"id": receipt["id"], "text": "Erfolg"}, *before]
    finally:
        reader.close()
        command("stop")
    print("Desktop UI · Browser confirmed and verified the exact note, including retry.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=["chromium", "firefox", "webkit"], default="chromium")
    engine = parser.parse_args().engine
    with (
        tempfile.TemporaryDirectory(prefix="pcp-fixture-", dir=ROOT / "desktop") as tmp,
        sync_playwright() as browser,
    ):
        home = Path(tmp).resolve()
        worker = subprocess.Popen(
            [sys.executable, "-m", "pcp.desktop"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env={**os.environ, "PCP_DESKTOP_DATA_DIR": str(home / "data")},
            text=True,
            encoding="utf-8",
        )
        try:
            options = {"executable_path": os.environ.get("PCP_CHROMIUM")} if engine == "chromium" else {}
            client = getattr(browser, engine).launch(**options)
            check(home, worker, client)
            verify_note_navigation(client, worker)
            client.close()
        finally:
            worker.stdin.close()
            worker.wait(timeout=8)


if __name__ == "__main__":
    main()
