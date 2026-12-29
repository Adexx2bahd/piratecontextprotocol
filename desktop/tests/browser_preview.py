"""Verify the standalone desktop preview, the guided tour, locales and isolation."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

DESKTOP = Path(__file__).resolve().parents[1]
LANGUAGES = {
    "en": "Choose what to share",
    "de": "Wähle deine Inhalte",
    "hi": "क्या साझा करना है, चुनें",
    "id": "Pilih yang ingin dibagikan",
    "pt-BR": "Escolha o que compartilhar",
}
SIZES = [(320, 660), (390, 844), (640, 540), (746, 600), (912, 760), (1280, 900)]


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

# Exercise rendered controls in the browser so the layout matrix only needs
# one round trip per viewport. No invocation of the app's navigation helpers.
CHECK_SECTIONS = """async ({navigation, first, memoryTitle}) => {
    const get = selector => document.querySelector(selector)
    const coach = get('#coach')
    const frame = () => new Promise(resolve => requestAnimationFrame(resolve))
    const click = async selector => {
        const el = get(selector)
        if (!el?.getClientRects().length || el.disabled) throw Error('Unavailable control ' + selector)
        el.click()
        await frame()
    }
    const navigate = async (section, parent) => {
        await click('#sources [data-do=' + parent + ']')
        if (section !== parent && section !== 'devices') {
            if (coach.open) throw Error('Parent tour repeated for '+section)
            await click('#workspace [data-do=' + section + ']')
        }
    }
    const checks = {}
    // Drop targets are armed and disarmed when opening and closing dialogs.
    // No tour may request a native picker, a grant, a write or a clipboard copy.
    const core = window.__TAURI__.core
    const invoke = core.invoke
    const sideEffects = []
    core.invoke = (command, args) => {
        if (command !== 'project_drop_target' && !(command === 'desktop' && args?.action === 'state'))
            sideEffects.push(command === 'desktop' ? args?.action : command)
        return invoke(command, args)
    }
    try {
        for (const [section, parent] of Object.entries(navigation)) {
            let step = 0
            const check = (condition, reason) => {
                if (!condition) throw Error([document.documentElement.lang, innerWidth, section, step, reason].join(' · '))
            }
            if (!first || section !== 'memory') await navigate(section, parent)
            check(!get('#dialog').open, 'navigation menu still open')
            check(coach.open === first, 'unexpected first-visit state')
            const pageTitle = get('#section-title').textContent
            const title = section === 'memory' ? memoryTitle : pageTitle
            if (first) {
                check(get('#coach-title')?.textContent === title, 'wrong automatic tour')
                await click('[data-guide=skip]')
                check(!coach.open, 'skip did not close the tour')
            }
            await click('#tour-replay')
            check(get('#coach-title')?.textContent === title, 'wrong replay')
            const titles = []
            while (coach.open) {
                check(++step <= 4, 'tour did not finish')
                await document.fonts.ready
                const box = get('.bubble').getBoundingClientRect()
                const aim = get('.halo').getBoundingClientRect()
                const content = get('.bubble-content')
                check(aim.width > 0 && aim.height > 0, 'missing highlight')
                const anchor = tipTarget()
                const rect = anchor.getBoundingClientRect()
                const x = rect.left + rect.width/2
                const y = rect.top + rect.height/2
                const contains = r => x >= r.left && x <= r.right && y >= r.top && y <= r.bottom
                const pane = anchor.closest('#workspace,#sources,#footer')
                check(contains(aim) && pane && contains(pane.getBoundingClientRect()), 'offscreen highlight')
                check(box.left >= 0 && box.top >= 0 && box.right <= innerWidth+1 &&
                    box.bottom <= innerHeight+1, 'bubble outside window')
                check(box.left >= aim.right || box.right <= aim.left || box.top >= aim.bottom ||
                    box.bottom <= aim.top, 'bubble covers highlight')
                check(content.scrollWidth <= content.clientWidth + 1, 'bubble content clipped')
                check(get('#sources [aria-current=page]')?.dataset.do === parent, 'wrong active parent')
                check(get('#section-title').textContent === pageTitle, 'wrong section')
                const write = get('#allow-write')
                check((['devices', 'memory'].includes(section) ? !write : write && !write.checked) && get('#live').hidden,
                      'unexpected access')
                if (section === 'memory') {
                    check(get('#footer [data-do=share-memory]') && !get('#footer [data-do=share]'),
                        'personal memory should have its own share action')
                    check(!get('#library input[type=checkbox]'), 'individual memory checkbox')
                }
                check(!get('#library [data-item]:checked'), 'items selected by tour')
                titles.push(get('#coach-title').textContent.trim())
                await click('[data-guide=next]')
            }
            check(step >= 3 && titles.every(Boolean), 'incomplete tour')
            for (const selector of ['html','#workspace','#footer','#welcome','#live','#dialog']) {
                const el = get(selector)
                check(el.scrollWidth <= el.clientWidth+1, selector + ' too wide')
            }
            if (innerWidth === 912) {
                await click('[data-tip=' + section + ']')
                check(coach.open && !get('[data-guide=next]'), 'individual help should stay separate')
                await click('.bubble-bottom [data-guide=close]')
                check(!coach.open, 'help did not close')
            }
            if (section === 'memory') {
                await click('#footer [data-do=share-memory]')
                check(get('#dialog').open && get('#dialog [data-do=confirm-memory]'),
                    'personal memory skipped the warning')
                check(document.activeElement === get('#dialog .dlgfoot [data-do=close]'),
                    'warning should focus Cancel')
                for (const selector of ['#dialog', '#dialog .contents', '#dialog .dlgfoot']) {
                    const el = get(selector)
                    check(el.scrollWidth <= el.clientWidth + 1, selector + ' warning too wide')
                }
                await click('#dialog .dlgfoot [data-do=close]')
                check(!get('#dialog').open && get('#live').hidden, 'cancel started sharing')
            }
            check(!sideEffects.length, 'unexpected requests ' + sideEffects.join(', '))
            checks[section] = titles
        }
    } finally {
        core.invoke = invoke
    }
    return checks
}"""


def verify_positions(page, url):
    """Keep the text and targets visible in each language and window size."""
    for language, title in LANGUAGES.items():
        page.goto(url + "#tour/" + language)
        page.reload()
        expect(page.locator("#coach-title")).to_have_text(title)
        for index, (width, height) in enumerate(SIZES):
            page.set_viewport_size({"width": width, "height": height})
            tours = page.evaluate(
                CHECK_SECTIONS, dict(navigation=NAVIGATION, first=index == 0, memoryTitle=title)
            )
            if index == 0:
                reference = tours
            else:
                assert tours == reference, (language, width, "the steps changed after replay")


def verify(page, url):
    traffic = []
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: traffic.append(r.url.split("#")[0]))
    page.route("https://**/*", lambda route: route.abort())
    page.route("http://**/*", lambda route: route.abort())
    page.set_default_timeout(4000)

    def click(cmd):
        if cmd in NAVIGATION:
            parent = NAVIGATION[cmd]
            page.locator(f'#sources [data-do="{parent}"]').click()
            if parent != cmd and cmd != "devices":
                expect(coach).to_be_hidden()
                page.locator(f'#workspace [data-do="{cmd}"]').click()
            return
        page.locator(f'[data-do="{cmd}"]:visible').last.click()

    def skip_section(section):
        expect(coach).to_be_visible()
        expect(page.locator("#coach-title")).to_have_text(page.locator("#section-title").inner_text())
        expect(page.locator('#sources [aria-current="page"]')).to_have_attribute(
            "data-do", NAVIGATION[section]
        )
        coach.locator("[data-guide=skip]").click()
        expect(coach).to_be_hidden()

    page.goto(url)
    page.evaluate("document.fonts.ready")
    expect(page.locator("#studio")).to_contain_text("Nothing shared")
    expect(page.locator("#workspace")).to_be_visible()
    expect(page.locator("#welcome")).to_be_hidden()
    coach = page.locator("#coach")
    expect(coach).to_be_visible()
    expect(page.locator("#coach-title")).to_have_text(LANGUAGES["en"])
    expect(page.locator("#allow-write")).to_have_count(0)
    # Change languages in the middle of the tour. Changing the UI must not
    # issue a grant or move the user to another step.
    for code, title in LANGUAGES.items():
        page.locator("#tour-language").select_option(code)
        expect(page.locator("html")).to_have_attribute("lang", code)
        expect(page.locator("#coach-title")).to_have_text(title)
    page.locator("#tour-language").select_option("auto")
    for step in range(4):
        expect(coach).to_contain_text(f"Step {step + 1} of 4")
        coach.locator("[data-guide=next]").click()
    expect(coach).to_be_hidden()
    expect(page.locator("#allow-write")).to_have_count(0)
    expect(page.locator('#footer [data-do="share-memory"]')).to_be_enabled()
    click("share-memory")
    expect(page.locator('#dialog [data-do="confirm-memory"]')).to_have_text("Start & copy prompt")
    page.keyboard.press("Escape")
    expect(page.locator("#dialog")).to_be_hidden()
    expect(page.locator("#live")).to_be_hidden()
    # Replaying Projects from the empty project picker must leave it open.
    click("projects")
    skip_section("projects")
    click("tour")
    expect(coach).to_be_visible()
    coach.locator("[data-guide=next]").click()
    expect(coach).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator('#sources [data-do="projects"]')).to_have_attribute("aria-current", "page")
    expect(page.locator('[data-do="new-project"]')).to_be_visible()
    expect(page.locator("#live")).to_be_hidden()
    click("settings")
    click("tutorial")
    expect(page.locator("#accept-sample-relay")).to_have_count(0)
    click("start-sample")
    expect(page.locator("#live")).to_contain_text("No real link")
    page.locator("#answer-code").fill("FJ-WRONG")
    click("check-answer")
    expect(page.locator("#match")).to_contain_text("does not match")
    page.get_by_role("button", name="Try in demo chat").click()
    expect(page.locator(".answer-card")).to_contain_text("€437")
    expect(page.locator(".answer-card")).to_contain_text("note.2")
    click("stop")
    click("files")
    skip_section("files")
    click("pick-files")
    chosen = page.locator("#library [data-item]:checked")
    expect(chosen.first).to_be_checked()
    before = chosen.evaluate_all("items => items.map(el => el.dataset.item)")
    page.locator("#studio [data-show=tour]").click()
    skip_section("files")
    assert chosen.evaluate_all("items => items.map(el => el.dataset.item)") == before
    click("devices")
    skip_section("devices")
    click("screen")
    skip_section("screen")
    click("choose-window")
    page.locator("#display").select_option("window")
    click("use-screen")
    expect(page.locator("#workspace .preview")).to_be_visible()
    click("tour")
    expect(coach).to_be_visible()
    for _ in range(4):
        if not coach.is_visible():
            break
        coach.locator("[data-guide=next]").click()
    expect(coach).to_be_hidden()
    expect(page.locator("#workspace .preview")).to_be_visible()
    expect(page.locator("#live")).to_be_hidden()
    click("files")
    expect(coach).to_be_hidden()
    assert chosen.evaluate_all("items => items.map(el => el.dataset.item)") == before
    page.locator("#studio [data-show=workspace]").click()
    expect(page.locator('#library input[type="checkbox"], #library [data-do="toggle-all"]')).to_have_count(0)
    expect(page.locator('#footer [data-do="copy-memory"], #allow-write')).to_have_count(0)
    page.locator("#memory-kind").select_option("linked")
    linked = page.locator("#memory-results .memory-row")
    expect(linked).to_have_count(1)
    expect(linked).to_contain_text("Created via link")
    expect(linked).to_contain_text("Start project updates")
    related = linked.locator("[data-do=related-note]")
    expect(related).to_have_attribute("data-id", "2")
    related.click()
    expect(page.locator(".memory-scope")).to_contain_text("Related memories")
    assert page.evaluate("memoryView.anchor") == "2"
    expect(page.locator("#library [data-item]:checked")).to_have_count(0)
    expect(page.locator("#live")).to_be_hidden()
    click("clear-memory-search")
    note = page.locator("#memory-results .memory-row").first
    expect(note).to_be_visible()
    expect(note).to_contain_text("Write reports in British English.")
    page.locator("#memory-kind").select_option("linked")
    click("share-memory")
    click("confirm-memory")
    expect(page.locator("#live")).to_be_visible()
    copied = page.locator("#studio-prompt")
    expect(copied).to_contain_text("Open my personal Freebotter memory directly.")
    expect(copied).to_contain_text("ACCESS WRITE ENABLED")
    assert "://" not in copied.inner_text() and "NONCE" not in copied.inner_text()
    assert len(copied.inner_text().split()) <= 45
    expect(page.locator("#live")).to_contain_text("Read & write")
    expect(
        page.locator('#live [data-do="copy"], #live [data-do="reviewer"], #live [data-do="examples"]')
    ).to_have_count(0)
    expect(page.locator("#title")).to_have_text("Memory sharing is on")
    expect(page.locator("#live .shared-items")).to_have_text("Memories · 3")
    click("stop")
    expect(page.locator("#live")).to_be_hidden()
    expect(page.locator('#library input[type="checkbox"]')).to_have_count(0)
    # Selection across theme, language and tool changes belongs to projects.
    click("projects")
    skip_section("projects")
    page.locator("#project-select").select_option(label="Project Fjord")
    selected_note = page.locator("#memory-results .memory-row .choice input").first
    selected_note.check()
    click("settings")
    page.locator("#appearance").select_option("dark")
    page.locator("#language-preference").select_option("pt-BR")
    click("settings-save")
    expect(page.locator("#dialog")).to_be_hidden()
    expect(page.locator("html")).to_have_attribute("data-appearance", "dark")
    expect(page.locator("html")).to_have_attribute("lang", "pt-BR")
    expect(selected_note).to_be_checked()
    expect(note).to_contain_text("Final budget approved")
    page.locator("#language").select_option("auto")
    click("devices")
    skip_section("devices")
    click("terminal")
    skip_section("terminal")
    click("projects")
    expect(coach).to_be_hidden()
    expect(selected_note).to_be_checked()
    click("terminal")
    expect(coach).to_be_hidden()
    click("start-terminal")
    expect(page.locator("#live")).to_contain_text("Diagnostics")
    click("stop")
    page.locator("#studio [data-show=live]").click()
    expect(page.locator("#title")).to_contain_text("Project Fjord")
    click("stop")
    assert not page.evaluate("""() => {
      const slots=s=>JSON.stringify((s.match(/\\{[a-zA-Z]+\\}/g)||[]).sort())
      return [...translations].some(([k,r])=>r.length!==4 || r.some(s=>!s.trim() || slots(k)!==slots(s)))
    }""")
    verify_positions(page, url)
    # Direct workspace links open their requested content with no overlay.
    # A different section still receives its first-visit tour.
    page.goto(f"{url}#workspace/de/projects")
    page.reload()
    expect(page.locator('#sources [aria-current="page"]')).to_have_attribute("data-do", "projects")
    expect(page.locator("#project-select")).to_be_visible()
    expect(coach).to_be_hidden()
    click("devices")
    skip_section("devices")
    for section, parent in NAVIGATION.items():
        page.goto(f"{url}#tour/de/{section}")
        page.reload()
        expect(coach).to_be_visible()
        expect(page.locator("html")).to_have_attribute("lang", "de")
        expect(page.locator('#sources [aria-current="page"]')).to_have_attribute("data-do", parent)
        expect(page.locator("#live")).to_be_hidden()
        page.keyboard.press("Escape")
    assert not errors, errors
    assert traffic and all(u == url for u in traffic), "Unexpected preview request"
    assert page.evaluate("localStorage.length") == 0
    print(
        "Standalone preview passed. Eight independent tours and replays, isolated sample, "
        "five languages and six window sizes."
    )


def main():
    with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
        file = Path(work) / "preview.html"
        subprocess.run([sys.executable, str(DESKTOP / "tools" / "preview.py"), str(file)], check=True)
        browser = pw.chromium.launch(executable_path=os.getenv("PCP_CHROMIUM"))
        try:
            url = file.resolve().as_uri()
            page = browser.new_page(
                viewport={"width": 912, "height": 760}, reduced_motion="reduce", locale="en-US"
            )
            verify(page, url)
            page.close()
            for locale, lang in [
                ("de-AT", "de"),
                ("hi-IN", "hi"),
                ("id-ID", "id"),
                ("pt-BR", "pt-BR"),
                ("fr-FR", "en"),
                ("en-IN", "en"),
            ]:
                page = browser.new_page(locale=locale, reduced_motion="reduce")
                page.goto(url + "#welcome")
                expect(page.locator("html")).to_have_attribute("lang", lang)
                page.locator("#accept-license").check()
                page.locator('[data-do="acknowledge"]').click()
                expect(page.locator("#coach-title")).to_have_text(LANGUAGES[lang])
                expect(page.locator("#workspace")).to_be_visible()
                expect(page.locator('[data-do="start-sample"]')).to_have_count(0)
                page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
