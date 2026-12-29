"""Check warning and destructive-action contrast in Freebotter's offline desktop preview."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

DESKTOP = Path(__file__).resolve().parents[1]
MIN_CONTRAST = 4.5

# Chromium resolves color-mix() and composites translucent backgrounds in sRGB.
# Measure the text color itself, independently of glyph antialiasing and font size.
COLORS = """el => {
    const ctx = document.createElement('canvas').getContext('2d')
    const pixel = () => Array.from(ctx.getImageData(0, 0, 1, 1).data)
    const paint = color => {
        ctx.fillStyle = color
        ctx.fillRect(0, 0, 1, 1)
    }
    ctx.globalCompositeOperation = 'destination-over'
    for (let node = el; node; node = node.parentElement) {
        const style = getComputedStyle(node)
        if (style.opacity !== '1' || style.filter !== 'none' || style.backgroundImage !== 'none')
            throw Error('Expected a solid surface for ' + node.tagName + '.' + node.className)
        paint(style.backgroundColor)
        if (pixel()[3] === 255) break
    }
    const background = pixel()
    if (background[3] !== 255) throw Error('Missing opaque background')
    ctx.globalCompositeOperation = 'source-over'
    paint(getComputedStyle(el).color)
    return [pixel().slice(0, 3), background.slice(0, 3)]
}"""


def luminance(rgb):
    """WCAG relative luminance from 8-bit sRGB channels."""
    channels = [v / 255 for v in rgb]
    r, g, b = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(element, label):
    expect(element).to_be_visible()
    assert element.inner_text().strip(), f"{label} has no visible text"
    colors = element.evaluate(COLORS)
    dark, light = sorted(map(luminance, colors))
    ratio = (light + 0.05) / (dark + 0.05)
    assert ratio >= MIN_CONTRAST, f"{label} {colors} has contrast {ratio:.3f}:1, expected ≥{MIN_CONTRAST}:1"
    return ratio


def button_states(page, selector, theme):
    button = page.locator(selector)
    expect(button).to_be_enabled()
    measurements = []

    def measure(state, pseudo):
        assert button.evaluate("(el, pseudo) => el.matches(pseudo)", pseudo), (theme, selector, state)
        measurements.append(contrast(button, f"{theme} {selector} {state}"))

    page.mouse.move(0, 0)
    measure("normal", ":not(:hover, :focus, :active)")
    page.keyboard.press("Tab")
    button.focus()
    measure("focus", ":focus-visible:not(:hover)")
    page.keyboard.press("Tab")
    button.hover()
    measure("hover", ":hover:not(:active, :focus)")
    page.mouse.down()
    try:
        measure("active", ":active")
    finally:
        # Release outside the button so checking a pressed Delete never deletes a memory.
        page.mouse.move(0, 0)
        page.mouse.up()
    return measurements


def verify(page, url, appearance, system):
    theme = f"{appearance} (system {system})"
    page.goto(url + "#workspace/en")
    page.locator("header [data-do=settings]").click()
    page.locator("#appearance").select_option(appearance)
    page.locator("#dialog [data-do=settings-save]").click()
    expect(page.locator("html")).to_have_attribute("data-appearance", appearance)
    expect(page.locator("#dialog")).to_be_hidden()

    # Trigger a real validation error, then inspect the delete confirmation without accepting it.
    page.locator("#memory-results [data-do=new]").click()
    page.locator("#dialog [data-do=save]").click()
    ratios = [contrast(page.locator("#dialog #error.msg"), f"{theme} validation error")]
    page.keyboard.press("Escape")
    rows = page.locator("#memory-results .memory-row")
    rows.first.hover()
    initial_count = rows.count()
    rows.first.locator("[data-do=remove]").click()
    expect(page.locator("#modal-heading")).to_have_text("Delete memory?")
    ratios.extend(button_states(page, "#dialog .btn.danger[data-do=delete]", theme))
    page.keyboard.press("Escape")
    expect(rows).to_have_count(initial_count)

    page.locator("#footer [data-do=share-memory]").click()
    warning = page.locator("#dialog .memory-risk")
    ratios.append(contrast(warning.locator("b"), f"{theme} memory warning title"))
    paragraphs = warning.locator("p")
    expect(paragraphs.first).to_be_visible()
    for number, paragraph in enumerate(paragraphs.all(), 1):
        ratios.append(contrast(paragraph, f"{theme} memory warning paragraph {number}"))
    page.locator("#dialog [data-do=confirm-memory]").click()
    expect(page.locator("#title")).to_have_text("Memory sharing is on")
    ratios.append(contrast(page.locator("#live .risk"), f"{theme} write access"))
    stop = "#footer .btn.stop[data-do=stop]"
    ratios.extend(button_states(page, stop, theme))
    page.locator(stop).click()
    expect(page.locator("#live")).to_be_hidden()
    expect(page.locator("#footer [data-do=share-memory]")).to_be_visible()
    print(f"{theme} · {len(ratios)} contrast checks · minimum {min(ratios):.2f}:1")


def main():
    with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
        preview = Path(work) / "preview.html"
        subprocess.run([sys.executable, str(DESKTOP / "tools/preview.py"), str(preview)], check=True)
        browser = pw.chromium.launch(executable_path=os.getenv("PCP_CHROMIUM"))
        try:
            for appearance, system in (
                ("dark", "light"),
                ("light", "dark"),
                ("auto", "dark"),
                ("auto", "light"),
            ):
                page = browser.new_page(
                    color_scheme=system, reduced_motion="reduce", offline=True, service_workers="block"
                )
                page.set_default_timeout(4000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.route("http://**/*", lambda route: route.abort())
                page.route("https://**/*", lambda route: route.abort())
                verify(page, preview.resolve().as_uri(), appearance, system)
                assert not errors, errors
                page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
