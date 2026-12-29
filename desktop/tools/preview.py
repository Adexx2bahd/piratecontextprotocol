"""Bundle the actual desktop UI and an isolated in-memory bridge into one offline preview."""

import argparse
import base64
import hashlib
import json
import re
import runpy
from pathlib import Path
from types import SimpleNamespace

DESKTOP = Path(__file__).resolve().parents[1]
UI = DESKTOP / "ui"
FRAME = """
html{background:#9cd0ee radial-gradient(ellipse at 2% 2%,#ffcdb7,transparent 58%);display:grid;place-items:center;min-height:100%}
#waves{z-index:-1;position:fixed;inset:0;width:100%;height:100%;pointer-events:none}
body{position:relative;width:min(1140px,calc(100vw - 54px));height:min(790px,calc(100dvh - 106px));margin-top:42px;border-radius:18px;box-shadow:0 20px 60px -10px #0f24654f,0 0 0 1px #0f25491f;overflow:visible}
body>header{border-radius:18px 18px 0 0}
#sources{border-bottom-left-radius:18px}
#footer{border-radius:0 0 18px 0}
#footer:before{border-radius:0 0 0 18px}
body[data-view=live] #footer,#welcome{border-radius:0 0 18px 18px}
#studio{position:absolute;left:2px;right:2px;top:-51px;font:12px Inter,sans-serif;display:flex;align-items:center;justify-content:space-between;gap:8px;color-scheme:light}
#studio>span{width:181px;display:flex;align-items:center;gap:8px}
#studio>span:first-child{font-weight:bold}
#studio>span:last-child{justify-content:flex-end}
#studio>span:first-child:before{content:'';background:#146de7;border-radius:100%;width:7px;height:7px}
#studio div{padding:3px;display:flex;gap:1px;background:#ffffff55;border-radius:10px}
#studio button{padding:8px 14px;font:12px Inter,sans-serif;border-radius:8px}
#studio button[aria-current]{background:#fff;color:#161c26;font-weight:bold;box-shadow:0 1px 3px #20150725}
#studio button:hover{color:#0056b9}
#studio-prompt{margin-top:12px;padding-top:12px;border-top:1px solid var(--line);font-size:13px;line-height:1.55;white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}
#studio{color:#152841}
body>main{border-radius:0 0 0 18px}
@media(min-width:1000px) and (min-height:635px){body[data-view=workspace] #footer:has(.inspector){grid-column:3}}
@media(max-width:745px){#sources{border-radius:0}#footer{border-radius:0 0 18px 18px}}
body[data-view=workspace]>main{border-radius:0}
#toast{bottom:8px}
@media(max-width:850px){body{width:calc(100vw - 20px);height:calc(100dvh - 80px);margin-top:46px}#studio{top:-48px}#studio>span:first-child{display:none}#studio button{padding-inline:10px}}
@media(max-width:545px){body{height:calc(100dvh - 81px);margin-top:64px}#studio{top:-66px;flex-direction:column;gap:4px}#studio div{width:100%;justify-content:space-evenly}#studio button{flex:1;padding-inline:5px}#studio>span:last-child{width:auto;font-size:11px}}
"""
BAR = """
<svg id="waves" viewBox="0 0 1600 1000" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
<defs>
<linearGradient id="tide" x2="90%" y2="100%"><stop stop-color="#f9aa90"/><stop offset=".23" stop-color="#f6caba"/><stop offset=".58" stop-color="#c1d9fb"/><stop offset="1" stop-color="#458dd0"/></linearGradient>
<linearGradient id="crest" x2="86%" y2="100%"><stop stop-color="#92d7ed"/><stop offset="1" stop-color="#3275bf"/></linearGradient>
<linearGradient id="bay" x2="10%" y2="90%"><stop stop-color="#113382"/><stop offset="1" stop-color="#1754ac"/></linearGradient>
</defs>
<rect width="1600" height="1000" fill="url(#tide)"/>
<path fill="url(#crest)" d="M0 206C612 717 831 -62 1600 55V1000H0Z"/>
<path fill="#85acef" d="M0 291C581 831 801 -64 1600 353V1000H0Z"/>
<path fill="url(#bay)" d="M0 584C545 1049 1278 1144 1600 430V1000H0Z"/>
</svg>
<nav id="studio" data-label="Preview steps">
<span data-text="Desktop preview"></span>
<div><button data-show="tour" data-text="Tour"></button><button data-show="workspace" data-text="Workspace"></button><button data-show="live" data-text="Live share"></button></div>
<span data-text="Simulated · Nothing shared"></span>
</nav>
"""
ROUTER = """
;(() => {
 const tabs = document.querySelectorAll('#studio [data-show]')
 for(const tab of tabs) tab.addEventListener('click',()=>{
  if(tab.dataset.show==='tour' && document.body.dataset.view==='workspace'){
   document.querySelector('#tour-replay').click()
   return
  }
  location.hash=tab.dataset.show+(languageChoice==='auto'?'':'/'+languageChoice)
  location.reload()
 })
 new MutationObserver(()=>{
  const mode=document.body.dataset.guided==='true'?'tour':document.body.dataset.view
  tabs.forEach(b=>{
   if(b.dataset.show===mode) b.setAttribute('aria-current','page')
   else b.removeAttribute('aria-current')
  })
 }).observe(document.body,{attributes:true,attributeFilter:['data-view','data-guided']})
})()
"""


def embed(path):
    kind = {".webp": "image/webp", ".woff": "font/woff", ".ttf": "font/ttf"}[path.suffix]
    return "data:" + kind + ";base64," + base64.b64encode(path.read_bytes()).decode()


def preview_prompts():
    """Render the same short introductions as the installed app, without any real addresses."""
    handoff = runpy.run_path(str(DESKTOP.parent / "src/pcp/desktop_guidance.py"))["handoff"]
    scopes = {
        "selection": {},
        "memory": {"personal_memory": True},
        "collaboration": {"collaborate": True},
        "project": {"project_name": "demo"},
        "files": {"entries": True},
        "window": {"screen": SimpleNamespace(live=True), "kind": "window"},
        "display": {"screen": SimpleNamespace(live=True), "kind": "display"},
        "computer": {"computer": True},
        "folder": {"folder": True},
        "diagnostics": {"terminal": True},
        "sample": {"sample_code": "demo"},
    }
    prompts = {}
    for key, values in scopes.items():
        for write in (False, True):
            share = SimpleNamespace(
                **{field: None for conf in scopes.values() for field in conf},
                memories=None,
                write=write,
                writer=SimpleNamespace(cap="editor") if write else None,
                url="https://preview.invalid/reader",
            )
            vars(share).update(values)
            prompts[key + ("-editor" if write else "")] = handoff(share).rsplit("\n\n", 1)[0]
    return prompts


def build():
    source = (UI / "index.html").read_text(encoding="utf-8")
    config = json.loads((DESKTOP / "src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    policies = {
        "prompts": preview_prompts(),
        "license": (DESKTOP.parent / "LICENSE").read_text(encoding="utf-8"),
        "version": config["version"],
    }
    for lang, page in (("en", "relay-terms"), ("de", "relay-regeln")):
        policies[lang] = (DESKTOP / "legal" / (page + ".txt")).read_text(encoding="utf-8")
    scripts = [
        r"window.previewPolicies=" + json.dumps(policies).replace("<", r"\u003c"),
        (DESKTOP / "tests/preview.js").read_text(encoding="utf-8"),
        ROUTER,
    ]
    for name in re.findall(r'<script src="([\w-]+.js)" defer></script>', source):
        scripts.append((UI / name).read_text(encoding="utf-8"))
    if len(scripts) != 13:
        raise ValueError("Check desktop script inventory.")
    source = re.sub(r'<script src="[\w-]+.js" defer></script>', "", source)
    stylesheets = re.findall(r'<link rel="stylesheet" href="([\w-]+.css)" />', source)
    if stylesheets != ["app.css", "desktop.css", "file-browser.css"]:
        raise ValueError("Check desktop stylesheet inventory.")
    css = "\n".join((UI / name).read_text(encoding="utf-8") for name in stylesheets) + FRAME
    source = re.sub(r'<link rel="stylesheet" href="[\w-]+.css" />', "", source)
    source = source.replace("</head>", "<style>" + css + "</style></head>")
    source = source.replace("<body>", "<body>" + BAR)
    script = "\n;\n".join(scripts)
    assert "</script" not in script.lower()
    source = source.replace("</body>", "<script>" + script + "</script></body>")
    for f in [*(UI / "fonts").glob("*.woff"), *(UI / "fonts").glob("*.ttf"), *UI.glob("*.webp")]:
        name = f.relative_to(UI).as_posix()
        if name in source:
            source = source.replace(name, embed(f))
    script = source.split("<script>", 1)[1].split("</script>", 1)[0].encode("utf-8")
    digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
    policy = f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; font-src data:; img-src data:; base-uri 'none'; form-action 'none'"
    source = source.replace(
        "<head>", '<head><meta http-equiv="Content-Security-Policy" content="' + policy + '">'
    )
    credits = "\n".join(p.read_text(encoding="utf-8") for p in sorted((UI / "fonts").glob("*-OFL.txt")))
    return source.replace("</html>", "<!-- " + credits.replace("--", "- -") + " -->\n</html>")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    path = parser.parse_args().out
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build().encode("utf-8"))
