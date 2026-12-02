"""Browser test of the suggestions webview (media/sidebar/main.js + main.css) in headless Chromium.

The page gets the same kind of CSP as the extension's webview (nonce script, no inline styles), a mocked
acquireVsCodeApi() that records every posted message, and VS Code theme variables (dark and light). Render
messages come from the real view model (node out/test/webview/makeSample.js). Screenshots: test/artifacts/.

    npx tsc -p . && uv run --no-project --python 3.12 --with pytest --with playwright==1.65.3 \
        python -m pytest -q test/webview
"""
import json
import pathlib
import subprocess

import pytest
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[2]
MEDIA = ROOT / "media" / "sidebar"
ART = ROOT / "test" / "artifacts"

THEMES = {
    "dark": {
        "--vscode-foreground": "#cccccc", "--vscode-descriptionForeground": "#9d9d9d", "--vscode-editor-background": "#1f1f1f",
        "--vscode-sideBar-background": "#181818", "--vscode-panel-border": "#2b2b2b", "--vscode-focusBorder": "#0078d4",
        "--vscode-textLink-foreground": "#4daafc", "--vscode-button-background": "#0078d4", "--vscode-button-foreground": "#ffffff",
        "--vscode-button-hoverBackground": "#026ec1", "--vscode-button-secondaryBackground": "#313131",
        "--vscode-button-secondaryForeground": "#cccccc", "--vscode-button-secondaryHoverBackground": "#3c3c3c",
        "--vscode-badge-background": "#616161", "--vscode-badge-foreground": "#f8f8f8",
        "--vscode-editor-findMatchHighlightBackground": "rgba(234,92,0,.33)", "--vscode-textBlockQuote-border": "#616161",
        "--vscode-textBlockQuote-background": "#2b2b2b", "--vscode-textCodeBlock-background": "#2b2b2b",
        "--vscode-font-family": "-apple-system, sans-serif", "--vscode-font-size": "13px",
        "--vscode-editor-font-family": "Menlo, monospace",
    },
    "light": {
        "--vscode-foreground": "#3b3b3b", "--vscode-descriptionForeground": "#717171", "--vscode-editor-background": "#ffffff",
        "--vscode-sideBar-background": "#f8f8f8", "--vscode-panel-border": "#e5e5e5", "--vscode-focusBorder": "#005fb8",
        "--vscode-textLink-foreground": "#005fb8", "--vscode-button-background": "#005fb8", "--vscode-button-foreground": "#ffffff",
        "--vscode-button-hoverBackground": "#0258a8", "--vscode-button-secondaryBackground": "#e5e5e5",
        "--vscode-button-secondaryForeground": "#3b3b3b", "--vscode-button-secondaryHoverBackground": "#cccccc",
        "--vscode-badge-background": "#cccccc", "--vscode-badge-foreground": "#3b3b3b",
        "--vscode-editor-findMatchHighlightBackground": "rgba(234,92,0,.22)", "--vscode-textBlockQuote-border": "#e5e5e5",
        "--vscode-textBlockQuote-background": "#f8f8f8", "--vscode-textCodeBlock-background": "#f2f2f2",
        "--vscode-font-family": "-apple-system, sans-serif", "--vscode-font-size": "13px",
        "--vscode-editor-font-family": "Menlo, monospace",
    },
}

HARNESS = """<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src file:; img-src file: data:; font-src file:; script-src 'nonce-t3st'">
<link href="{css}" rel="stylesheet">
<script nonce="t3st">
  window.__posted = [];
  window.acquireVsCodeApi = () => ({{ postMessage: (m) => window.__posted.push(JSON.parse(JSON.stringify(m))),
                                      getState: () => undefined, setState: () => undefined }});
  const vars = {theme};
  for (const k in vars) document.documentElement.style.setProperty(k, vars[k]);
</script>
</head><body>
<div id="root" tabindex="0"><div class="empty">Loading…</div></div>
<script nonce="t3st" src="{js}"></script>
</body></html>"""


@pytest.fixture(scope="session")
def sample(tmp_path_factory):
    out = tmp_path_factory.mktemp("sample") / "sample.json"
    js = ROOT / "out" / "test" / "webview" / "makeSample.js"
    assert js.exists(), "run `npx tsc -p .` first (out/test/webview/makeSample.js missing)"
    subprocess.run(["node", str(js), str(out)], check=True)
    return json.loads(out.read_text())


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


class Panel:
    def __init__(self, page, errors):
        self.page, self.errors = page, errors

    def render(self, msg):
        self.page.evaluate("m => window.postMessage(m, '*')", msg)
        self.page.wait_for_function("() => window.__posted.some(m => m.type === 'rendered')")
        return self.last("rendered")

    def posted(self):
        return self.page.evaluate("() => window.__posted")

    def clear(self):
        self.page.evaluate("() => { window.__posted = []; }")

    def last(self, type_=None):
        ms = [m for m in self.posted() if type_ is None or m["type"] == type_]
        return ms[-1] if ms else None

    def click(self, sel):
        self.clear()
        self.page.click(sel)
        return self.posted()


@pytest.fixture
def panel(browser, tmp_path, request):
    theme = getattr(request, "param", "dark")
    html = tmp_path / "harness.html"
    html.write_text(HARNESS.format(css=(MEDIA / "main.css").as_uri(), js=(MEDIA / "main.js").as_uri(),
                                   theme=json.dumps(THEMES[theme])))
    page = browser.new_page(viewport={"width": 420, "height": 1500})
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(html.as_uri())
    page.wait_for_function("() => window.__posted.some(m => m.type === 'ready')")
    yield Panel(page, errors)
    page.close()


def expected_cards(view):
    out = []
    for g in view["groups"]:
        out += [c["id"] for c in g["main"]]
        if g["engineOpen"]:
            out += [c["id"] for c in g["engine"]]
    return out


# ------------------------------------------------------------------------------------------------ tests

@pytest.mark.parametrize("panel", ["dark", "light"], indirect=True)
def test_renders_sentence_groups_badges_and_screenshot(panel, sample, request):
    msg = sample["msgs"]["main"]
    v, ids = msg["view"], sample["ids"]
    r = panel.render(msg)
    assert r["cards"] == expected_cards(v)
    assert r["focused"] == ids["Okafor2002"] and not r["empty"]
    p = panel.page
    # sentence head: location, text with span marks, cite chips
    assert p.inner_text(".sent-meta .loc") == "02.tex:41"
    assert p.inner_text(".sent-text") == v["plain"]
    assert p.eval_on_selector_all(".sent-text mark", "els => els.map(e => e.textContent)") == \
        ["heat flow", "strain waves", "charge carriers"]
    assert p.get_attribute(".sent-text mark.hot", "data-span-at") == str(v["plain"].index("heat flow"))
    assert p.inner_text(".chips .chip") == "Hollis2001"
    # review note, sentence note, comment with reply
    assert p.text_content(".box.review .lbl") == "Review · needed a citation · cited ✓"
    assert "nocite" in p.get_attribute(".box.review", "class")   # already cited: not highlighted
    assert "flexural phonons" in p.inner_text(".box.note")
    assert "claude:" in p.inner_text(".box.cmt .reply")
    # groups: whole sentence first, then spans in sentence order; engine collapsed; skipped hidden
    heads = p.eval_on_selector_all(".group-h", "els => els.map(e => e.firstElementChild.textContent)")
    assert heads == ["Whole sentence", "heat flow", "strain waves", "charge carriers"]
    assert p.locator(f'.card[data-id="{ids["Engine2020a"]}"]').count() == 0
    assert "more (engine) · 1" in p.inner_text('[data-act="engine"]')
    assert p.locator(f'.card[data-id="{ids["Skipped2018"]}"]').count() == 0
    assert "1 skipped/rejected" in p.inner_text(".toolbar .stats")
    # badges on the first card
    c = f'.card[data-id="{ids["Ivers2007"]}"]'
    badges = p.eval_on_selector_all(f"{c} .c-head .b", "els => els.map(e => e.className + ':' + e.textContent)")
    assert "b bib-yes:in bib" in badges and "b v-supports:supports" in badges and "b conf-high:high" in badges
    assert "b src:review" in badges and "b rec:rec" in badges
    assert "p. 3 · verbatim" in p.inner_text(f"{c} .c-quote .pg")
    assert p.inner_text(f'{c} [data-act="pdf"]') == "PDF p.3"
    assert "Good overview." in p.inner_text(f"{c} .c-notes")
    assert "staged" in p.inner_text(f'.card[data-id="{ids["Paloma2011"]}"] .c-head')
    assert "not in pool/bib" in p.inner_text(f'.card[data-id="{ids["Zeleny2011"]}"] .c-head')
    assert "span lost" in p.inner_text(f'.card[data-id="{ids["Lost2000"]}"] .c-head')
    assert p.locator(f'.card[data-id="{ids["Hollis2001"]}"] .c-status.cited').inner_text() == "✓ cited"
    # ticks: order numbers, block buttons only where the block has ticks
    assert p.inner_text(f'.card[data-id="{ids["Halvorsen2019"]}"] .selno') == "1"
    assert p.inner_text(f'.card[data-id="{ids["Paloma2011"]}"] .selno') == "3"
    assert p.inner_text('.group[data-group="12|heat flow"] .gh-btn') == "Cite 2 ticked after this span"
    assert p.inner_text('.group[data-group="12|"] .gh-btn') == "Cite 1 ticked at the end"
    assert p.locator('.group[data-group="12|strain waves"] .gh-hint').count() == 1
    assert p.inner_text('[data-act="citeTicked"][data-where="end"]') == "Cite ticked (3)"
    # focused card and "After span" only on cards whose span was found
    assert "focused" in p.get_attribute(f'.card[data-id="{ids["Okafor2002"]}"]', "class")
    assert p.locator(f'.card[data-id="{ids["Okafor2002"]}"] [data-act="span"]').count() == 1
    assert p.locator(f'.card[data-id="{ids["Lost2000"]}"] [data-act="span"]').count() == 0
    # theme: buttons take the VS Code button colours
    bg = p.eval_on_selector(f'{c} .btn.cite', "e => getComputedStyle(e).backgroundColor")
    assert bg in ("rgb(0, 120, 212)", "rgb(0, 95, 184)")
    ART.mkdir(parents=True, exist_ok=True)
    p.screenshot(path=str(ART / f"sidebar-{request.node.callspec.params['panel']}.png"), full_page=True)
    assert not panel.errors, panel.errors   # includes CSP violations


def test_card_buttons_post_messages(panel, sample):
    ids = sample["ids"]
    panel.render(sample["msgs"]["main"])
    c = lambda key: f'.card[data-id="{ids[key]}"]'  # noqa: E731
    assert panel.click(f'{c("Ivers2007")} [data-act="end"]') == [{"type": "cite", "id": ids["Ivers2007"], "where": "end"}]
    assert panel.click(f'{c("Okafor2002")} [data-act="span"]') == [{"type": "cite", "id": ids["Okafor2002"], "where": "span"}]
    assert panel.click(f'{c("Paloma2011")} [data-act="cursor"]') == [{"type": "cite", "id": ids["Paloma2011"], "where": "cursor"}]
    assert panel.click(f'{c("Paloma2011")} [data-act="skip"]') == [{"type": "status", "id": ids["Paloma2011"], "status": "skipped"}]
    assert panel.click(f'{c("Halvorsen2019")} [data-act="reject"]') == [{"type": "status", "id": ids["Halvorsen2019"], "status": "rejected"}]
    assert panel.click(f'{c("Kettering2012")} input[data-act="tick"]') == [{"type": "tick", "id": ids["Kettering2012"]}]
    # the checkbox does not change by itself: the extension's next render decides
    assert not panel.page.is_checked(f'{c("Kettering2012")} input[data-act="tick"]')
    assert panel.click(f'{c("Ivers2007")} [data-act="pdf"]') == [{"type": "openPdf", "key": "Ivers2007", "page": 3}]
    assert panel.click(f'{c("Ivers2007")} [data-act="link"]') == \
        [{"type": "openLink", "url": "https://doi.org/10.0000/synth.2007.1"}]
    assert panel.click(f'{c("Paloma2011")} [data-act="link"]') == [{"type": "openLink", "url": "https://arxiv.org/abs/1401.0001"}]
    assert panel.click(f'{c("Kettering2012")} .c-title') == [{"type": "focus", "id": ids["Kettering2012"]}]
    # block + toolbar buttons
    assert panel.click('.group[data-group="12|heat flow"] .gh-btn') == [{"type": "citeGroup", "group": "12|heat flow"}]
    assert panel.click('.group[data-group="12|"] .gh-btn') == [{"type": "citeGroup", "group": "12|"}]
    assert panel.click('[data-act="citeTicked"][data-where="end"]') == [{"type": "citeTicked", "where": "end"}]
    assert panel.click('[data-act="citeTicked"][data-where="cursor"]') == [{"type": "citeTicked", "where": "cursor"}]
    assert panel.click('[data-act="citeTicked"][data-where="span"]') == [{"type": "citeTicked", "where": "span"}]
    assert panel.click('[data-act="clearTicks"]') == [{"type": "clearTicks"}]
    assert panel.click('[data-act="toggleSkipped"]') == [{"type": "toggleSkipped"}]
    assert panel.click('[data-act="engine"]') == [{"type": "toggleEngine", "group": "12|"}]
    assert panel.click('.sent-text mark:nth-of-type(2)') == \
        [{"type": "focusSpan", "spanAt": sample["msgs"]["main"]["view"]["plain"].index("strain waves")}]
    assert not panel.errors, panel.errors


def test_show_skipped_engine_open_and_reopen(panel, sample):
    ids = sample["ids"]
    msg = sample["msgs"]["skipped"]
    r = panel.render(msg)
    assert r["cards"] == expected_cards(msg["view"])
    assert ids["Engine2020a"] in r["cards"] and ids["Skipped2018"] in r["cards"]
    assert "compact" in panel.page.get_attribute(f'.card[data-id="{ids["Engine2020a"]}"]', "class")
    assert "▾ more (engine)" in panel.page.inner_text('[data-act="engine"]')
    assert "on" in panel.page.get_attribute('[data-act="toggleSkipped"]', "class").split()
    assert panel.page.is_disabled('[data-act="citeTicked"][data-where="end"]')
    assert panel.click(f'.card[data-id="{ids["Skipped2018"]}"] [data-act="reopen"]') == \
        [{"type": "status", "id": ids["Skipped2018"], "status": "open"}]
    ART.mkdir(parents=True, exist_ok=True)
    panel.page.screenshot(path=str(ART / "sidebar-show-skipped.png"), full_page=True)


def test_selection_box(panel, sample):
    msg = sample["msgs"]["selection"]
    r = panel.render(msg)
    assert r["selCards"] == ["Okafor2002", "Brandt2016", "Other2020"]
    p = panel.page
    assert p.inner_text(".sel-live .sl-text") == "“conduct heat flow”"
    assert "3 papers · hybrid · rated by the local model" in p.inner_text(".sel-live .sl-status")
    first = '.sl-card[data-key="Okafor2002"]'
    assert "supports · P 0.91" in p.inner_text(f"{first} .c-head")
    assert "Okafor, Lund, Moss" in p.inner_text(f"{first} .c-meta")
    assert "Brändt et al." in p.inner_text('.sl-card[data-key="Brandt2016"] .c-meta')
    assert "author match" in p.inner_text('.sl-card[data-key="Brandt2016"] .c-head')
    assert p.inner_text(f"{first} .selno") == "1"
    assert p.inner_text('[data-act="selCiteTicked"]') == "Cite 1 ticked after selection"
    assert panel.click(f'{first} [data-act="selCite"]') == [{"type": "selCite", "key": "Okafor2002"}]
    assert panel.click('.sl-card[data-key="Brandt2016"] input[data-act="selTick"]') == [{"type": "selTick", "key": "Brandt2016"}]
    assert panel.click('.sl-card[data-key="Other2020"] [data-act="selAdd"]') == [{"type": "selAdd", "k": 2}]
    assert panel.click(f'{first} [data-act="pdf"]') == [{"type": "openPdf", "key": "Okafor2002", "page": 2}]
    assert panel.click('[data-act="selCiteTicked"]') == [{"type": "selCiteTicked"}]
    ART.mkdir(parents=True, exist_ok=True)
    p.screenshot(path=str(ART / "sidebar-selection.png"), full_page=True)
    assert panel.click('[data-act="selClose"]') == [{"type": "selClose"}]
    # loading state
    panel.render(sample["msgs"]["loading"])
    assert "Searching the pool" in p.inner_text(".sel-live .sl-status")
    assert not panel.errors, panel.errors


def test_keyboard_shortcuts(panel, sample):
    ids = sample["ids"]
    panel.render(sample["msgs"]["main"])   # focused: Okafor2002
    p = panel.page
    p.focus("#root")
    expect = {
        "j": {"type": "move", "delta": 1}, "k": {"type": "move", "delta": -1},
        "e": {"type": "cite", "id": ids["Okafor2002"], "where": "end"},
        "a": {"type": "cite", "id": ids["Okafor2002"], "where": "span"},
        "u": {"type": "cite", "id": ids["Okafor2002"], "where": "cursor"},
        "s": {"type": "status", "id": ids["Okafor2002"], "status": "skipped"},
        "r": {"type": "status", "id": ids["Okafor2002"], "status": "rejected"},
        "x": {"type": "tick", "id": ids["Okafor2002"]},
        "g": {"type": "citeTicked", "where": "end"}, "G": {"type": "citeTicked", "where": "cursor"},
        "h": {"type": "toggleSkipped"},
    }
    for key, m in expect.items():
        panel.clear()
        p.keyboard.press(key)
        assert panel.posted() == [m], key


def test_empty_state_and_rerender_keeps_scroll(panel, sample):
    r = panel.render(sample["msgs"]["empty"])
    assert r["empty"] and r["cards"] == []
    assert panel.page.inner_text("#root") == "citeditor server is not running."
    panel.page.set_viewport_size({"width": 420, "height": 300})
    panel.render(sample["msgs"]["main"])
    panel.page.evaluate("() => { document.scrollingElement.scrollTop = 200; }")
    keep = dict(sample["msgs"]["main"], keepScroll=True)
    panel.clear()
    panel.render(keep)
    assert panel.page.evaluate("() => document.scrollingElement.scrollTop") == 200
    panel.clear()
    panel.render(sample["msgs"]["main"])   # new sentence: back to the top
    assert panel.page.evaluate("() => document.scrollingElement.scrollTop") == 0


def test_html_is_escaped(panel, sample):
    msg = json.loads(json.dumps(sample["msgs"]["main"]))
    msg["view"]["groups"][0]["main"][0]["title"] = '<img src=x onerror="window.__pwned=1">'
    msg["view"]["plain"] = "<b>bold</b> " + msg["view"]["plain"]
    msg["view"]["spans"] = []
    panel.render(msg)
    assert panel.page.evaluate("() => window.__pwned") is None
    assert panel.page.locator(".c-title img").count() == 0
    assert panel.page.inner_text(".sent-text").startswith("<b>bold</b>")


def test_block_header_stays_visible_below_sentence_head_while_scrolling(panel, sample):
    """Regression (review): .group-h was sticky at top: 0 like .sent-head, so the pinned block header ("Cite N
    ticked after this span") slid under the opaque sentence head and could not be seen or clicked."""
    page = panel.page
    page.set_viewport_size({"width": 360, "height": 500})   # a normal sidebar height
    panel.render(sample["msgs"]["main"])
    g = '.group[data-group="12|heat flow"]'
    page.evaluate("""sel => { const g = document.querySelector(sel);
        const top = g.getBoundingClientRect().top + window.scrollY;
        window.scrollTo(0, top + g.getBoundingClientRect().height / 2); }""", g)
    page.wait_for_timeout(100)
    res = page.evaluate("""sel => {
        const btn = document.querySelector(sel + ' .gh-btn'); const r = btn.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        const head = document.querySelector('.sent-head').getBoundingClientRect();
        const gr = document.querySelector(sel).getBoundingClientRect();
        return { btnTop: r.top, headBottom: head.bottom, groupTop: gr.top, hitIsBtn: hit === btn };
    }""", g)
    assert res["groupTop"] < res["headBottom"], f"scrolled into the block: {res}"
    assert res["btnTop"] >= res["headBottom"] - 1, f"block header pinned below the sentence head: {res}"
    assert res["hitIsBtn"], f"'Cite N ticked' button is covered while scrolling its block: {res}"
    assert not panel.errors
