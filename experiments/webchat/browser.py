"""Local-only browser check with disposable data and an independent fresh reader."""

import json
import os
import re
import secrets
import socket
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import quote

import uvicorn
from playwright.sync_api import expect, sync_playwright

from pcp.app import create_app
from pcp.cockpit import make_cockpit
from pcp.cockpit.account import Owner
from pcp.config import Settings
from pcp.storage import Storage


def exercise(browser, origin, password):
    errors = []
    owner = browser.new_context(permissions=["clipboard-read", "clipboard-write"])
    ui = owner.new_page()
    ui.set_default_timeout(5000)
    ui.on("pageerror", lambda e: errors.append(type(e).__name__))
    if password:
        ui.goto(origin + "/pcp/admin/#chat")
        ui.locator("input[name=username]").fill("owner")
        ui.locator("#password").fill(password)
        ui.locator("button[type=submit]").click()
    else:
        ui.goto(origin + "/#chat")
    ui.locator('input[name=notes][value="1"]').check()
    ui.get_by_text("Optional sources and writing").click()
    ui.locator('[value="writing"]').check()
    ui.locator('[value="mac"]').check()
    ui.locator('[value="actions"]').check()
    ui.locator('[value="files"]').check()
    ui.locator("#share-files").set_input_files(
        {"name": "approved.md", "mimeType": "text/markdown", "buffer": b"437 euros."}
    )
    ui.locator("#file-list input[type=checkbox]").last.check()
    ui.locator("#review-files").click()
    ui.locator("#review-source").click()
    ui.locator("#online").click()
    expect(ui.locator("#file-status")).to_contain_text("active")
    message = ui.locator("#transfer").input_value()
    assert message.count(origin) == 1
    assert ui.evaluate("navigator.clipboard.readText()") == message
    entry = message.splitlines()[-1]
    reader = browser.new_page()
    reader.set_default_timeout(5000)
    ui.get_by_text("Connect your Mac", exact=True).click()
    pairing = json.loads(ui.locator("#pairing").input_value())
    executor = ui.locator("#executor").input_value()
    base = origin + "/pcp/chat/v1/act/" + pairing["request_id"] + "/"
    assert executor.startswith(base)
    key = executor.removeprefix(base)
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", key)
    assert pairing["key"] not in message and key not in message
    assert key not in ui.locator("#pairing").input_value()
    assert key not in ui.evaluate("JSON.stringify([localStorage,sessionStorage])")
    sent = []
    ui.on("request", lambda r: sent.append(r) if r.url.startswith(base) else None)

    def private():
        # Inspect text and form properties, including hidden fields, without logging any credential.
        public = ui.evaluate("""() => {
          const clone = document.body.cloneNode(true)
          clone.querySelector('#executor').remove()
          return [clone.outerHTML, ...[...document.querySelectorAll('input:not(#executor),textarea')].map(e=>e.value)].join(' ')
        }""")
        assert key not in public and key not in reader.content()
        assert key not in ui.evaluate("navigator.clipboard.readText()")
        assert not ui.locator('a[href*="/pcp/chat/v1/act/"]').count()

    # Drop the first successful result only after the actual server response. No retry before a click.
    ui.evaluate("""() => {
        const send = window.fetch.bind(window)
        let drop = true
        window.actionChecks = []
        window.fetch = async (target, options) => {
          const address = new URL(target, location.href)
          if (!address.pathname.startsWith('/pcp/chat/v1/act/')) return send(target,options)
          window.actionChecks.push(address.origin === location.origin && options.method === 'GET' &&
            options.credentials === 'omit' && options.mode === 'same-origin' &&
            options.redirect === 'error' && options.cache === 'no-store' &&
            options.referrerPolicy === 'no-referrer' && !options.body && !options.headers)
          const response = await send(target,options)
          if (drop && response.ok) {
            drop = false
            throw Error('Simulated response loss')
          }
          return response
        }
    }""")
    # A synthetic emitter exercises the real socket and the owner action form.
    # It never touches a real Mac, opens any file or captures any image.
    ui.evaluate(
        """pair => new Promise((ok,fail) => {
        const ws=new WebSocket(pair.connection.replace(/^http/,'ws'), 'pcp-chat.v1')
        const fields={sample_title:'',sample_message:''}
        let revision=0, preview=''
        ws.onopen=()=>ws.send(JSON.stringify({source:'mac',key:pair.key,request_id:pair.request_id}))
        ws.onerror=()=>fail(Error("Pair failed"))
        ws.onmessage=e=>{
          const {t,id,op,state:observed,target,text:input}=JSON.parse(e.data)
          if (t==='ready') return ok(true)
          const reply=payload=>ws.send(JSON.stringify({id,...payload}))
          const state='v'+revision
          if (t==='read') return reply({
            state,lines:['Title '+fields.sample_title,'Message '+fields.sample_message,'Preview '+preview],
            actions:[{op:'text',target:'sample_title'},{op:'text',target:'sample_message'},{op:'preview',target:'sample_preview'}]})
          if (t!=='act'||observed!==state) return reply({error:'denied'})
          if (op==='text' && target in fields) fields[target]=input
          else if (op==='preview' && target==='sample_preview') preview=fields.sample_title
          else return reply({error:'denied'})
          reply({state:'v'+(++revision),status:'verified'})
        }
    })""",
        pairing,
    )
    reader.goto(entry)
    reader.get_by_role("link", name=re.compile("^MAC")).click()
    assert "sample_title" in reader.inner_text("body")
    private()
    observed = ui.locator("input[name=state]")
    text = ui.locator("textarea[name=text]")
    target = ui.locator("select[name=target]")
    apply = ui.get_by_role("button", name="Apply on Mac")
    receipt = ui.get_by_role("button", name="Check receipt")
    result = ui.locator("#action-result")
    observed.fill("v0")
    for reserved in (".", "..", "--"):
        text.fill(reserved)
        apply.click()
    value = "Synthetic workspace / München !'()* + A&B? #42 %"
    text.fill(value)
    assert not sent
    apply.click()
    expect(result).to_contain_text("Not verified")
    assert len(sent) == 1
    url = sent[0].url
    nonce = url.removeprefix(executor + "/n/").split("/")[0]
    assert re.fullmatch(r"[a-zA-Z0-9_-]{16}", nonce)
    assert url == f"{executor}/n/{nonce}/b/playground/text/v0/sample_title/" + quote(value, safe="")
    receipt.click()
    expect(result).to_have_text("Receipt verified · STATE v1")
    assert sent[1].url == executor + "/receipt/" + nonce
    apply.click()
    expect(result).to_have_text("Verified on device · STATE v1")
    assert sent[2].url == url
    reader.reload()
    assert value in reader.inner_text("body")
    nonces = {nonce}
    for i, (choice, path) in enumerate(
        [
            ("sample_preview", "preview/v1/sample_preview"),
            ("clear_title", "clear/v2/sample_title"),
            ("sample_message", "text/v3/sample_message/Next%0Amessage"),
            ("clear_message", "clear/v4/sample_message"),
        ],
        1,
    ):
        observed.fill(f"v{i}")
        target.select_option(choice)
        if choice == "sample_message":
            text.fill("Next\nmessage")
        else:
            expect(text).to_be_hidden()
        expect(receipt).to_be_hidden()
        assert len(sent) == i + 2
        apply.click()
        expect(result).to_have_text(f"Verified on device · STATE v{i + 1}")
        current = sent[-1].url.removeprefix(executor + "/n/").split("/")[0]
        assert re.fullmatch(r"[a-zA-Z0-9_-]{16}", current) and current not in nonces
        nonces.add(current)
        assert sent[-1].url == f"{executor}/n/{current}/b/playground/" + path
        reader.reload()
        assert f"STATE v{i + 1}" in reader.inner_text("body")
        if choice == "sample_message":
            assert "Next\nmessage" in reader.inner_text("pre")
    assert ui.evaluate("window.actionChecks") == [True] * len(sent)
    for req in sent:
        assert req.method == "GET" and req.post_data is None
        assert not {
            "authorization",
            "cookie",
            "referer",
            "content-type",
            "x-pcp-csrf",
            "x-pcp-cockpit",
        }.intersection(req.all_headers())
    private()
    reader.goto(entry)
    assert "note.2" not in reader.inner_text("body")
    reader.get_by_role("link", name=re.compile("^FILES")).click()
    reader.get_by_role("link", name="FILE 1", exact=True).click()
    assert "437 euros." in reader.inner_text("body")
    ui.locator("#stop-files").click()
    expect(ui.locator("#file-status")).to_contain_text("ended")
    reader.goto(entry)
    for label in ("WRITE", "NUMBERS", "DIGIT 4", "DIGIT 3", "DIGIT 7", "FOLLOW euros", "PREVIEW"):
        reader.get_by_role("link", name=re.compile("^" + re.escape(label))).first.click()
    draft = reader.inner_text("#draft")
    assert json.loads(draft)["note"] == "437 euros."
    ui.locator("#draft").fill(draft)
    ui.locator("#inspect").click()
    expect(ui.locator("#save")).to_be_visible()
    ui.locator("#draft").fill(draft.replace("437", "43"))
    expect(ui.locator("#save")).to_have_count(0)
    ui.locator("#draft").fill(draft)
    ui.locator("#inspect").click()
    ui.locator("#save").click()
    expect(ui.locator("#proof-body")).to_contain_text("Saved and verified")
    reader.goto(entry)
    assert "437 euros." not in reader.inner_text("body")
    ui.locator("#new-chat").click()
    ui.locator("#review-source").click()
    ui.locator("#online").click()
    other = browser.new_page()
    other.goto(ui.locator("#transfer").input_value().splitlines()[-1])
    assert "437 euros." in other.inner_text("body")
    ui.locator("#stop").click()
    expect(ui.locator("#handoff")).to_contain_text("revoked")
    assert other.reload().status == 404
    ui.set_viewport_size({"width": 390, "height": 810})
    ui.get_by_role("button", name="New handoff").click()
    ui.locator("input[name=notes]").first.check()
    ui.locator("#review-source").click()
    ui.locator("#offline").click()
    assert origin not in ui.locator("#transfer").input_value()
    assert ui.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not errors, errors
    print("Combined handoff, isolated reader, save, fresh grant, revocation and mobile copy passed.")


def main(*, admin):
    with TemporaryDirectory() as folder, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        cfg = Settings(db_path=Path(folder) / "test.db", mount_prefix="/pcp/0.4", public_base_origin=origin)
        db = Storage(cfg.db_path)
        db.seed_nordlicht_v05_workspace()
        password = None
        if admin:
            password = secrets.token_urlsafe(27)
            Owner(db.db_path).set_password(password, username="owner")
            app = create_app(cfg, storage=db)
        else:
            app = make_cockpit(cfg, db)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.getenv("PCP_CHROMIUM"))
                exercise(browser, origin, password)
                browser.close()
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    main(admin=False)
    main(admin=True)
