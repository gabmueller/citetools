"""Browser end-to-end test (Playwright + chromium) against a server on temp copies.

Flow: load chapter, click a sentence, see cards, cite at end, cite after span, skip, edit above the sentence and
check the cards follow it, save to the temp copy, add a comment, reply via the CLI, see the reply.
"""
from __future__ import annotations

import json
import re
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from citeditor.segment import segment
from conftest import ROOT

pw = pytest.importorskip("playwright.sync_api")


def _chromium_ok() -> bool:
    try:
        with pw.sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:  # noqa: BLE001
        return False


if not _chromium_ok():
    pytest.skip("playwright's chromium is not installed (uv run --extra e2e playwright install chromium)",
                allow_module_level=True)

SENT = "Pristine flakes are cooled down to the"
S05_E2E = "As we will discuss subsequently, the flake width"
ARTIFACTS = ROOT / "tests" / "artifacts"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def server(tmp_path, thesis_copy, imported_db):
    db = tmp_path / "e2e" / "citeditor.sqlite"
    db.parent.mkdir()
    shutil.copy2(imported_db, db)
    port = free_port()
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    proc = subprocess.Popen([sys.executable, "-m", "citeditor", "--tex-root", str(thesis_copy / "chapters"), "--bib",
                             str(thesis_copy / "references.bib"), "--db", str(db), "--port", str(port), "--no-live"],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/api/state", timeout=1)
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.1)
    else:
        proc.kill()
        raise RuntimeError(proc.stdout.read().decode())
    yield {"url": url, "db": db, "tex": thesis_copy / "chapters", "proc": proc}
    proc.terminate()
    proc.wait(5)


def cm_line_of(page, needle):
    return page.evaluate("(n) => { for (let i = 0; i < cm.lineCount(); i++) if (cm.getLine(i).includes(n)) return i; return -1; }",
                         needle)


def click_sentence(page, needle):
    line = cm_line_of(page, needle)
    assert line >= 0
    page.evaluate("(l) => { cm.focus(); cm.setCursor({line: l, ch: 3}); }", line)
    page.wait_for_function("(n) => document.querySelector('.sent-text') && document.querySelector('.sent-text').textContent.startsWith(n)",
                           arg=needle)
    return line


def test_e2e(server):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server["url"])
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "03.tex")
        page.wait_for_function("cm.getValue().includes('Layered crystals as input')")
        page.wait_for_selector(".card")

        # 1. click a sentence -> its cards
        line = click_sentence(page, SENT)
        cards = page.locator("#tab-sentence .card")
        assert cards.count() >= 2
        assert page.locator(".group-h .span-t", has_text="dilution refrigerators").count() == 1
        fort = page.locator('#tab-sentence .card:has(.key:text-is("Ivers2007"))')
        assert fort.count() == 1
        assert "Fixture quote one." in fort.inner_text()
        page.screenshot(path=str(ARTIFACTS / "e2e_1_sentence.png"))

        # 2. cite after span
        fort.locator("[data-act=span]").click()
        page.wait_for_function("(l) => cm.getLine(l).includes('dilution refrigerators~\\\\cite{Ivers2007}')", arg=line)
        page.wait_for_function("document.querySelector('.card[data-id] .key') !== null")
        page.wait_for_function("""() => [...document.querySelectorAll('#tab-sentence .card')].some(c =>
            c.querySelector('.key').textContent === 'Ivers2007' && c.classList.contains('st-cited'))""")

        # 3. cite at end (first open card of the whole-sentence group)
        cited_line_before = page.evaluate("(l) => cm.getLine(l)", line)
        first_open = page.locator("#tab-sentence .card.st-open").first
        key = first_open.locator(".key").inner_text()
        first_open.locator("[data-act=end]").click()
        page.wait_for_function("(a) => cm.getLine(a[0]) !== a[1]", arg=[line, cited_line_before])
        new_line = page.evaluate("(l) => cm.getLine(l)", line)
        assert key in new_line and new_line.rstrip().endswith("}.")
        assert "\\cite{Lindqvist2015," + key + "}" in new_line or ("\\cite{" + key) in new_line

        page.wait_for_function("""(k) => [...document.querySelectorAll('#tab-sentence .card')].some(c =>
            c.querySelector('.key').textContent === k && c.classList.contains('st-cited'))""", arg=key)

        # 4. skip: the card disappears (skipped hidden) and is stored as skipped
        page.wait_for_selector("#tab-sentence .card.st-open")
        sid = page.locator("#tab-sentence .card.st-open").first.get_attribute("data-id")
        page.locator(f'#tab-sentence .card[data-id="{sid}"] [data-act=skip]').click()
        page.wait_for_function("(id) => !document.querySelector(`#tab-sentence .card[data-id='${id}']`)", arg=sid)
        state = urllib.request.urlopen(server["url"] + "/api/data?name=03.tex").read().decode()
        d = json.loads(state)
        assert next(s for s in d["suggestions"] if s["id"] == int(sid))["status"] == "skipped"

        # 5. edit text above the sentence: cards follow it
        page.evaluate("() => { cm.focus(); cm.replaceRange('A freshly inserted sentence that is entirely new here.\\n\\n', {line: 0, ch: 0}); }")
        page.evaluate("(l) => cm.setCursor({line: l + 2, ch: 5})", line)
        page.wait_for_function("(n) => document.querySelector('.sent-text').textContent.startsWith(n)", arg=SENT)
        page.wait_for_function("(l) => document.querySelector('.sent-meta .loc').textContent === 'Line ' + (l + 3)", arg=line)
        page.wait_for_selector('#tab-sentence .card:has(.key:text-is("Ivers2007"))')
        # also edit the sentence itself (reword) -> still the same cards after re-anchoring
        page.evaluate("(l) => { const t = cm.getLine(l); const k = t.indexOf('different stages'); cm.replaceRange('several stages', {line: l, ch: k}, {line: l, ch: k + 'different stages'.length}); }",
                      line + 2)
        page.wait_for_function("document.querySelector('.sent-text').textContent.includes('several stages')", timeout=8000)
        page.wait_for_selector('#tab-sentence .card:has(.key:text-is("Ivers2007"))')
        page.screenshot(path=str(ARTIFACTS / "e2e_2_after_edit.png"))

        # 6. save to the temp copy
        page.keyboard.press("Escape")
        page.keyboard.press("Control+s")
        page.wait_for_function("document.querySelector('#dirty').hidden")
        saved = (server["tex"] / "03.tex").read_text()
        assert saved.startswith("A freshly inserted sentence")
        assert "dilution refrigerators~\\cite{Ivers2007}" in saved and "several stages" in saved
        assert list((server["db"].parent / "backups").glob("03.*.tex"))

        # 7. comment -> reply via CLI -> reply visible
        page.locator("[data-act=scomment]").click()
        page.fill("#dlgForm textarea", "Which review covers cryogenic stages?")
        page.click("#dlgForm button[value=ok]")
        page.wait_for_selector(".box.cmt")
        out = subprocess.run([sys.executable, "-m", "citeditor.comments", "--db", str(server["db"]), "list", "--open"],
                             cwd=ROOT, capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        assert "Which review covers cryogenic stages" in out.stdout and "several stages" in out.stdout, out.stdout + out.stderr
        cid = out.stdout.split("## Comment #")[1].split()[0]
        r = subprocess.run([sys.executable, "-m", "citeditor.comments", "--db", str(server["db"]), "reply", cid,
                            "Ivers2007 (review) covers it, see Sec. II."], cwd=ROOT, capture_output=True, text=True,
                           env=dict(os.environ, PYTHONPATH=str(ROOT)))
        assert r.returncode == 0, r.stderr
        page.wait_for_selector(".box.cmt .reply", timeout=10000)
        assert "Ivers2007 (review)" in page.locator(".box.cmt .reply").inner_text()
        page.locator(".tab-btn[data-tab=comments]").click()
        page.wait_for_selector("#tab-comments .cm-item .reply")
        page.screenshot(path=str(ARTIFACTS / "e2e_3_comments.png"))
        assert not errors, errors
        browser.close()


def post(url, path, body):
    req = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=10).read().decode())


def test_e2e_qa1_regressions(server):
    """QA round 1: note focus across background refreshes, Ignore on the disk banner, card comment span,
    'needs citation' label on cited sentences, Add as suggestion for an existing engine candidate."""
    url = server["url"]
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url)
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "03.tex")
        page.wait_for_function("cm.getValue().includes('Layered crystals as input')")
        page.wait_for_selector(".card")

        # review label of an already cited sentence
        click_sentence(page, "Layered crystals as input")
        lbl = page.locator("#tab-sentence .box.review .lbl").first.inner_text()
        assert "cited" in lbl.lower() and lbl.lower() != "review · needs citation", lbl

        # 1. a background refresh must not steal focus from the card note textarea
        click_sentence(page, SENT)
        buf = page.evaluate("cm.getValue()")
        card = page.locator("#tab-sentence .card").first
        card.locator("[data-act=note]").click()
        ta = page.locator("#tab-sentence textarea[data-act=noteInput]")
        ta.wait_for()
        page.keyboard.type("first part ")
        page.evaluate("document.querySelector('#tab-sentence .sent-head').dataset.old = '1'")
        other = segment(buf)[0]
        post(url, "/api/notes", {"name": "03.tex", "anchor": other.norm, "text": "bump the version"})
        page.wait_for_function("!document.querySelector('#tab-sentence .sent-head').dataset.old", timeout=10000)
        assert page.evaluate("document.activeElement && document.activeElement.dataset.act") == "noteInput"
        page.keyboard.type("then this text with ijk")
        assert ta.input_value() == "first part then this text with ijk"
        assert page.evaluate("cm.getValue()") == buf
        assert page.evaluate("document.querySelector('[data-act=toggleSkipped]').classList.contains('on')") is False
        page.keyboard.press("Control+Enter")
        page.wait_for_selector(".unote:has-text('first part then this text with ijk')")

        # 2. a card comment does not take an unrelated editor selection as its span
        line = cm_line_of(page, SENT)
        page.evaluate("(l) => { cm.focus(); cm.setSelection({line: l, ch: 0}, {line: l, ch: 12}); }", line)
        page.wait_for_timeout(200)
        nospan = page.locator("#tab-sentence .card:not(:has([data-act=span]))").first
        nospan.locator("[data-act=comment]").click()
        page.wait_for_selector("#dlg[open]")
        assert "Span:" not in page.locator("#dlgForm .ctx").inner_text()
        page.click("#dlgForm button[value=cancel]")
        page.evaluate("() => { cm.setCursor(cm.getCursor('to')); }")

        # 3. 'Add as suggestion' for a key that is already an engine candidate shows that card
        eng = post(url, "/api/segment", {"name": "03.tex", "text": buf})
        d = json.loads(urllib.request.urlopen(url + "/api/data?name=03.tex").read().decode())
        cur = page.evaluate("S.cur")
        cand = [s for s in d["suggestions"] if s["source"] == "engine" and s["status"] == "open" and
                eng["suggestions"][str(s["id"])]["u"] == cur and s["title"]]
        assert cand, "no open engine candidate on the test sentence"
        if cand:
            s = cand[0]
            page.locator(".tab-btn[data-tab=search]").click()
            page.fill("#q", s["title"])
            page.press("#q", "Enter")
            page.wait_for_function("document.querySelector('#searchInfo').textContent.includes('papers')")
            res = page.locator(f'#searchResults .card:has(.key:text-is("{s["key"]}"))')
            assert res.count() >= 1, s["key"]
            res.first.locator("[data-sact=add]").click()
            page.wait_for_selector(f'#tab-sentence .card.focused[data-id="{s["id"]}"]', timeout=8000)
            assert "already suggested" in page.locator("#toast").inner_text()
            page.locator(".tab-btn[data-tab=sentence]").click()

        # 4. 'Ignore' on the changed-on-disk banner keeps it hidden
        f = server["tex"] / "03.tex"
        f.write_text(f.read_text() + "\n% changed outside\n")
        page.wait_for_selector("#banner:not([hidden])", timeout=10000)
        assert "changed on disk" in page.locator("#banner").inner_text()
        page.locator("#banner button", has_text="Ignore").click()
        page.wait_for_timeout(7000)
        assert page.locator("#banner").is_hidden()
        assert not errors, errors
        browser.close()


def test_e2e_qa2_save_shortcut_saves_once(server):
    """QA round 2: Cmd/Ctrl+S in the editor sent two saves (one failed with 500). Now one request, no error toast;
    the P-keys of own_papers.bib count as in the bib."""
    url = server["url"]
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors, saves = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: saves.append(r.status) if r.url.endswith("/api/save") else None)
        page.goto(url)
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "05_conclusion.tex")
        page.wait_for_function("S.file === '05_conclusion.tex' && cm.getValue().length > 0")
        f = server["tex"] / "05_conclusion.tex"
        for i, combo in enumerate(["Control+s", "Meta+s", "Control+s"]):
            page.evaluate("() => { cm.focus(); cm.setCursor({line: 0, ch: 0}); }")
            page.keyboard.type(f"word{i} ")
            saves.clear()
            page.keyboard.press(combo)
            page.wait_for_function("!document.querySelector('#toast').hidden && "
                                   "document.querySelector('#toast').textContent.includes('Saved')", timeout=8000)
            page.wait_for_timeout(600)
            assert saves == [200], (combo, saves)
            assert "Save failed" not in page.locator("#toast").inner_text()
            assert f.read_text().startswith(f"word{i} ")
            page.evaluate("document.querySelector('#toast').hidden = true")
        assert page.evaluate("S.bibKeys.has('OwnB2024') && S.bibKeys.has('OwnC2025')")
        assert not list(f.parent.glob(".*citeditor.tmp"))
        assert not errors, errors
        browser.close()


def test_e2e_feedback(server):
    """Supervisor feedback: marker, item (comment, span, image, PDF link), status, response, Ask Claude + CLI reply,
    chapter header, overview filter + jump to another chapter; screenshots in light and dark."""
    url = server["url"]
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    d = json.loads(urllib.request.urlopen(url + "/api/data?name=03.tex").read().decode())
    f5 = next(f for f in d["feedback"] if f["item_id"] == "R3-005")
    fid = f5["id"]
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url)
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "03.tex")
        page.wait_for_function("cm.getValue().includes('Layered crystals as input')")

        # 1. gutter marker (speech bubble per reviewer), click opens the item in the Sentence tab
        page.wait_for_selector(".fgm")
        assert page.locator(".fgm").count() >= 10
        marker = page.locator(f'.fgm[data-fb~="{fid}"]')
        assert "dim" not in marker.get_attribute("class")
        marker.click()
        item = page.locator(f'#tab-sentence .fb[data-fb="{fid}"]')
        item.wait_for()
        assert page.locator(".sent-text").inner_text().startswith(S05_E2E)
        assert "Cooling stages for example" in item.locator(".fb-comment").inner_text()
        assert "Renée" in item.locator(".fb-rev").inner_text()
        assert item.locator(".fcat").inner_text() == "physics"
        assert "guess" in item.locator(".hint").inner_text()
        assert item.locator(".fb-st").inner_text() == "Open"           # the guess is never the status
        assert page.locator(".sent-text .fbm").count() >= 1             # marked span highlighted in the sentence
        assert page.evaluate("document.querySelectorAll('.CodeMirror .s-fb').length") >= 1
        assert item.locator(".fb-pdf").get_attribute("href") == f"/api/feedback/{fid}/pdf#page=19"
        page.wait_for_function(f"document.querySelector('.fb[data-fb=\"{fid}\"] .fb-img').naturalWidth > 100")
        item.locator(".fb-img").click()
        page.wait_for_selector("#lightbox:not([hidden])")
        page.screenshot(path=str(ARTIFACTS / "e2e_fb_0_lightbox.png"))
        page.locator("#lightbox").click()
        page.wait_for_selector("#lightbox", state="hidden")
        page.screenshot(path=str(ARTIFACTS / "e2e_fb_1_item_light.png"))

        # 2. status
        item.locator("[data-act=fbStatus][data-st=addressed]").click()
        page.wait_for_selector(f'#tab-sentence .fb[data-fb="{fid}"] .fsb-addressed.on')
        page.wait_for_function(f"document.querySelector('.fgm[data-fb~=\"{fid}\"]').classList.contains('dim')")

        # 3. response note (saved automatically, survives re-renders)
        ta = page.locator(f'#tab-sentence textarea[data-fbresp="{fid}"]')
        ta.click()
        page.keyboard.type("Added cooling numbers and cited Ilse's comparison.")
        page.wait_for_selector(f'[data-fbsaved="{fid}"]:has-text("saved")', timeout=8000)
        api = json.loads(urllib.request.urlopen(url + "/api/data?name=03.tex").read().decode())
        g = next(f for f in api["feedback"] if f["id"] == fid)
        assert g["status"] == "addressed" and g["response"] == "Added cooling numbers and cited Ilse's comparison."
        assert g["history"][-1]["status"] == ["open", "addressed"]

        # 4. Ask Claude -> comment with the feedback context -> reply via the CLI -> reply on the item
        item.locator("[data-act=fbAsk]").click()
        page.wait_for_selector("#dlg[open]")
        assert "Cooling stages" in page.locator("#dlgForm .ctx").inner_text()
        page.fill("#dlgForm textarea", "Which paper is Ilse's?")
        page.click("#dlgForm button[value=ok]")
        page.wait_for_selector(f'#tab-sentence .fb[data-fb="{fid}"] .box.cmt')
        out = subprocess.run([sys.executable, "-m", "citeditor.comments", "--db", str(server["db"]), "list", "--open"],
                             cwd=ROOT, capture_output=True, text=True, env=env)
        assert "Supervisor feedback R3-005 from Renée" in out.stdout and "Which paper is Ilse's?" in out.stdout
        cid = out.stdout.split("## Comment #")[1].split()[0]
        r = subprocess.run([sys.executable, "-m", "citeditor.comments", "--db", str(server["db"]), "reply", cid,
                            "Probably the source comparison paper; check the refengine pool."], cwd=ROOT,
                           capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        page.wait_for_selector(f'#tab-sentence .fb[data-fb="{fid}"] .box.cmt .reply', timeout=10000)
        assert "source comparison" in page.locator(f'.fb[data-fb="{fid}"] .reply').inner_text()
        # the response draft is untouched by the background refresh
        assert ta.input_value() == "Added cooling numbers and cited Ilse's comparison."
        page.screenshot(path=str(ARTIFACTS / "e2e_fb_2_after_reply.png"))

        # 5. chapter-level items in the chapter header
        page.locator("[data-act=chapFbToggle]").click()
        page.wait_for_selector("#chapFb .fb .fb-id:text-is('R3-001')")
        page.locator("[data-act=chapFbToggle]").click()

        # 6. overview: counts, filter, jump to another chapter
        page.locator(".tab-btn[data-tab=feedback]").click()
        page.wait_for_selector(".fbo-row")
        assert page.locator(".fbo-h").first.inner_text().lower() == "chapter-level"
        assert "Addressed 1" in page.locator(".fb-counts").inner_text()
        page.locator(".fb-counts [data-fst=addressed]").click()
        page.wait_for_function("document.querySelectorAll('.fbo-row').length === 1")
        assert "R3-005" in page.locator(".fbo-row").inner_text() and "Added cooling" in page.locator(".fbo-row").inner_text()
        page.locator(".fb-counts [data-fst='']").click()
        page.select_option("select[data-ff=rev]", "Alice")
        page.wait_for_function("[...document.querySelectorAll('.fbo-row')].every(r => r.textContent.includes('Alice'))")
        assert page.locator(".fbo-row").count() == 3
        page.screenshot(path=str(ARTIFACTS / "e2e_fb_3_overview_light.png"))
        page.locator(".fbo-row:has-text('A2-002')").click()
        page.wait_for_function("S.file === '02.tex'")
        page.wait_for_function("document.querySelector('.sent-text') && document.querySelector('.sent-text').textContent.startsWith('The measured signal')")
        page.wait_for_selector("#tab-sentence .fb .fb-id:text-is('A2-002')")
        assert page.locator(".sent-text .fbm").inner_text() == "accumulated by the individual suspended layers"
        # export from the overview
        page.locator(".tab-btn[data-tab=feedback]").click()
        page.locator("[data-fx=export]").click()
        page.wait_for_selector("#tab-feedback .box.note:has-text('feedback_status.md')")
        md = (server["db"].parent / "feedback_status.md").read_text()
        assert "**R3-005** (p. 19, physics, line 7): **addressed**" in md and "Added cooling numbers" in md
        page.select_option("select[data-ff=rev]", "")
        assert not errors, errors

        # 7. dark mode screenshots
        dark = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        dark.goto(url)
        dark.wait_for_function("window.cm && document.querySelector('#file option')")
        dark.select_option("#file", "03.tex")
        dark.wait_for_selector(".fgm")
        dark.locator(f'.fgm[data-fb~="{fid}"]').click()
        dark.wait_for_selector(f'#tab-sentence .fb[data-fb="{fid}"] .reply')
        dark.screenshot(path=str(ARTIFACTS / "e2e_fb_4_item_dark.png"))
        dark.locator(".tab-btn[data-tab=feedback]").click()
        dark.wait_for_selector(".fbo-row")
        dark.screenshot(path=str(ARTIFACTS / "e2e_fb_5_overview_dark.png"))
        browser.close()


def test_e2e_qa3_feedback_regressions(server):
    """QA round 3: a response typed within the save debounce survives an immediate reload; a chapter-level
    'Ask Claude' comment reads 'chapter-level' (not 'line ?') with a context line in the Comments tab."""
    url = server["url"]
    d = json.loads(urllib.request.urlopen(url + "/api/data?name=03.tex").read().decode())
    f9 = next(f for f in d["feedback"] if f["item_id"] == "R3-009")
    f1 = next(f for f in d["feedback"] if f["item_id"] == "R3-001")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url)
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "03.tex")
        page.wait_for_selector(f'.fgm[data-fb~="{f9["id"]}"]')
        page.locator(f'.fgm[data-fb~="{f9["id"]}"]').click()
        ta = page.locator(f'#tab-sentence textarea[data-fbresp="{f9["id"]}"]')
        ta.click()
        page.keyboard.type("race text")
        page.locator(f'#tab-sentence .fb[data-fb="{f9["id"]}"] [data-act=fbStatus][data-st=discuss]').click()

        def resp():
            js = json.loads(urllib.request.urlopen(url + "/api/feedback").read().decode())
            return next(f for f in js["items"] if f["id"] == f9["id"])["response"]

        def wait_resp(want):
            for _ in range(50):
                if resp() == want:
                    break
                time.sleep(0.1)
            assert resp() == want
        wait_resp("race text")
        ta.click()
        page.keyboard.press("End")
        page.keyboard.type(" + more")
        page.reload()                                    # well within the 0.9 s debounce
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        wait_resp("race text + more")

        # chapter-level Ask Claude -> Comments tab
        page.select_option("#file", "03.tex")
        page.wait_for_function("cm.getValue().includes('Layered crystals as input')")
        page.locator("[data-act=chapFbToggle]").click()
        it = page.locator(f'#chapFb .fb[data-fb="{f1["id"]}"]')
        it.wait_for()
        it.locator("[data-act=fbAsk]").click()
        page.wait_for_selector("#dlg[open]")
        page.fill("#dlgForm textarea", "Where should the chapter outline go?")
        page.click("#dlgForm button[value=ok]")
        page.wait_for_selector(f'#chapFb .fb[data-fb="{f1["id"]}"] .box.cmt')
        page.locator(".tab-btn[data-tab=comments]").click()
        row = page.locator(".cm-item:has-text('Where should the chapter outline go?')")
        row.wait_for()
        assert "chapter-level" in row.inner_text() and "line ?" not in row.inner_text()
        assert "chapter-level supervisor feedback" in row.locator(".ctx").inner_text()
        page.screenshot(path=str(ARTIFACTS / "e2e_qa3_comments_chapter_level.png"))
        assert not errors, errors
        browser.close()


def test_e2e_cite_selected_at_cursor(server):
    """Several ticked cards -> one \\cite{a,b} at the editor cursor (button and Shift+G), not at the sentence end."""
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server["url"])
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "03.tex")
        page.wait_for_function("cm.getValue().includes('Layered crystals as input')")
        page.wait_for_selector(".card")
        line = click_sentence(page, SENT)
        before = page.evaluate("(l) => cm.getLine(l)", line)
        ch = before.index("dilution refrigerators") + len("dilution refrigerators")
        page.evaluate("(a) => cm.setCursor({line: a[0], ch: a[1]})", [line, ch])
        page.wait_for_function("(n) => document.querySelector('.sent-text').textContent.startsWith(n)", arg=SENT)

        def tick_two(n=2):
            boxes = page.locator("#tab-sentence .card.st-open [data-act=sel]")
            assert boxes.count() >= n
            keys = []
            for i in range(n):
                card = page.locator("#tab-sentence .card.st-open").nth(i)
                keys.append(card.locator(".key").inner_text())
                card.locator("[data-act=sel]").check()
                page.wait_for_function("(n) => document.querySelectorAll('#tab-sentence .card [data-act=sel]:checked').length === n",
                                       arg=i + 1)
            return keys

        # button: visible but disabled before anything is ticked
        btn = page.locator("[data-act=citeSelectedCursor]")
        assert btn.is_visible() and btn.is_disabled()
        keys = tick_two()
        page.locator("[data-act=citeSelectedCursor]").click()
        page.wait_for_function("(a) => cm.getLine(a[0]) !== a[1]", arg=[line, before])
        after = page.evaluate("(l) => cm.getLine(l)", line)
        assert after[:ch] == before[:ch]
        assert after[ch:].lstrip("~").startswith("\\cite{" + ",".join(keys) + "}"), after
        assert after.rstrip().endswith(before.rstrip()[-1])            # sentence end untouched
        page.wait_for_function("document.querySelectorAll('#tab-sentence .card [data-act=sel]:checked').length === 0")

        # keyboard: Shift+G at a new cursor position (start of the sentence's second word)
        before2 = after
        ch2 = before2.index(" ") + 1
        page.evaluate("(a) => cm.setCursor({line: a[0], ch: a[1]})", [line, ch2])
        keys2 = tick_two(1)                  # focus stays on the last ticked checkbox, as after a mouse click
        page.keyboard.press("Shift+G")
        page.wait_for_function("(a) => cm.getLine(a[0]) !== a[1]", arg=[line, before2])
        after2 = page.evaluate("(l) => cm.getLine(l)", line)
        assert after2[:ch2] == before2[:ch2]
        assert "\\cite{" + ",".join(keys2) + "}" in after2[ch2:ch2 + 200], after2
        assert "G" not in after2.replace(before2, "") or after2.count("G") == before2.count("G") + "".join(keys2).count("G")

        # editor shortcut: tick, then type in the editor at the cursor and press Shift+Alt+Enter
        page.wait_for_function("document.querySelectorAll('#tab-sentence .card [data-act=sel]:checked').length === 0")
        before3 = after2
        ch3 = len(before3.rstrip()) - 1                     # just before the final punctuation
        keys3 = tick_two(1)
        page.evaluate("(a) => { cm.focus(); cm.setCursor({line: a[0], ch: a[1]}); }", [line, ch3])
        page.keyboard.press("Shift+Alt+Enter")
        page.wait_for_function("(a) => cm.getLine(a[0]) !== a[1]", arg=[line, before3])
        after3 = page.evaluate("(l) => cm.getLine(l)", line)
        assert re.search(r"\\cite\{[^}]*\b" + re.escape(keys3[0]) + r"\}", after3), after3   # new or merged into the adjacent \cite
        assert len(after3.splitlines()) == 1
        assert not errors, errors
        browser.close()


def test_e2e_cite_selected_after_span_from_group_header(server):
    """Each block has its own button: it cites the cards ticked in THAT block (after its span / at the end); the
    header stays pinned below the sentence head while scrolling through the block."""
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 620})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server["url"])
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "03.tex")
        page.wait_for_function("cm.getValue().includes('Layered crystals as input')")
        page.wait_for_selector(".card")
        line = click_sentence(page, SENT)
        before = page.evaluate("(l) => cm.getLine(l)", line)
        span_hdr = '#tab-sentence .group-h:has(.span-t:text-is("dilution refrigerators"))'
        whole_hdr = '#tab-sentence .group-h:not(:has(.span-t))'
        # nothing ticked: a hint instead of a button
        assert "tick cards below" in page.locator(span_hdr).inner_text()
        assert page.locator(span_hdr + " [data-act=citeGroup]").count() == 0
        # tick one card in the span block and one in the whole-sentence block
        span_card = page.locator('#tab-sentence .group:has(.span-t:text-is("dilution refrigerators")) .card.st-open').first
        span_key = span_card.locator(".key").inner_text()
        span_card.locator("[data-act=sel]").check()
        page.wait_for_selector(span_hdr + " [data-act=citeGroup]")
        whole_card = page.locator('#tab-sentence .group:not(:has(.span-t)) .card.st-open').first
        whole_key = whole_card.locator(".key").inner_text()
        whole_card.locator("[data-act=sel]").check()
        page.wait_for_selector(whole_hdr + " [data-act=citeGroup]")
        assert "Cite 1 ticked after this span" in page.locator(span_hdr + " [data-act=citeGroup]").inner_text()
        assert "Cite 1 ticked at the end" in page.locator(whole_hdr + " [data-act=citeGroup]").inner_text()
        assert page.locator(span_hdr).evaluate("(e) => getComputedStyle(e).position") == "sticky"

        # scrolled into the span group: its header stays pinned right below the sticky sentence head
        geo = page.evaluate("""() => { const tab = document.querySelector('#tab-sentence');
            const sp = document.createElement('div'); sp.style.height = '2000px'; tab.appendChild(sp);   // short fixture
            const g = [...tab.querySelectorAll('.group')].find(x => x.querySelector('.span-t'));
            const head = tab.querySelector('.sent-head');
            tab.scrollTop += g.getBoundingClientRect().top - head.getBoundingClientRect().bottom + 60;
            const gh = g.querySelector('.group-h').getBoundingClientRect();
            return {headBottom: head.getBoundingClientRect().bottom, ghTop: gh.top, gTop: g.getBoundingClientRect().top}; }""")
        page.screenshot(path=str(ARTIFACTS / "e2e_span_header.png"))
        assert geo["gTop"] < geo["ghTop"] - 30, geo
        assert abs(geo["ghTop"] - geo["headBottom"]) <= 2, geo

        # span block button: only its own ticked card, right after the span
        page.locator(span_hdr + " [data-act=citeGroup]").click()
        page.wait_for_function("(a) => cm.getLine(a[0]) !== a[1]", arg=[line, before])
        after = page.evaluate("(l) => cm.getLine(l)", line)
        assert re.search(r"dilution refrigerators~\\cite\{[^}]*" + re.escape(span_key), after), after
        assert whole_key not in after.replace(before, "") or after.count(whole_key) == before.count(whole_key)
        # the whole-sentence tick is still there; its button cites it at the end
        page.wait_for_selector(whole_hdr + " [data-act=citeGroup]")
        before2 = after
        page.locator(whole_hdr + " [data-act=citeGroup]").click()
        page.wait_for_function("(a) => cm.getLine(a[0]) !== a[1]", arg=[line, before2])
        after2 = page.evaluate("(l) => cm.getLine(l)", line)
        assert after2.rstrip().endswith("}.") and whole_key in after2[after2.rindex("\\cite"):], after2
        page.wait_for_function("document.querySelectorAll('#tab-sentence .card [data-act=sel]:checked').length === 0")
        assert not errors, errors
        browser.close()


def test_e2e_ticks_persist_per_sentence(server):
    """Ticked cards stay ticked when moving to another sentence and back, and across a page reload."""
    OTHER = "Layered crystals as input"
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def open_03():
            page.goto(server["url"])
            page.wait_for_function("window.cm && document.querySelector('#file option')")
            page.select_option("#file", "03.tex")
            page.wait_for_function("cm.getValue().includes('Layered crystals as input')")
            page.wait_for_selector(".card")

        def ticked():
            return page.evaluate("""() => [...document.querySelectorAll('#tab-sentence .card')].filter(c =>
                c.querySelector('[data-act=sel]:checked')).map(c => c.querySelector('.key').textContent)""")

        open_03()
        click_sentence(page, SENT)
        cards = page.locator("#tab-sentence .card.st-open")
        keys = [cards.nth(1).locator(".key").inner_text(), cards.nth(0).locator(".key").inner_text()]
        cards.nth(1).locator("[data-act=sel]").check()
        page.wait_for_function("document.querySelectorAll('#tab-sentence .card [data-act=sel]:checked').length === 1")
        page.locator("#tab-sentence .card.st-open").nth(0).locator("[data-act=sel]").check()
        page.wait_for_function("document.querySelectorAll('#tab-sentence .card [data-act=sel]:checked').length === 2")

        click_sentence(page, OTHER)                               # another sentence: no ticks there
        assert ticked() == []
        click_sentence(page, SENT)                                # back: both ticks, order kept
        page.wait_for_function("document.querySelectorAll('#tab-sentence .card [data-act=sel]:checked').length === 2")
        assert sorted(ticked()) == sorted(keys)
        order = page.evaluate("""() => [...document.querySelectorAll('#tab-sentence .card')].filter(c =>
            c.querySelector('[data-act=sel]:checked')).map(c => [c.querySelector('.key').textContent, c.querySelector('.selno').textContent])""")
        assert {k: n for k, n in order} == {keys[0]: "1", keys[1]: "2"}
        assert "(2)" in page.locator("[data-act=citeSelected]").first.inner_text()

        page.reload()                                             # survives a reload
        open_03()
        click_sentence(page, SENT)
        page.wait_for_function("document.querySelectorAll('#tab-sentence .card [data-act=sel]:checked').length === 2")
        assert sorted(ticked()) == sorted(keys)

        # citing them clears the ticks of this sentence for good
        page.locator("[data-act=citeSelectedCursor]").first.wait_for()
        page.locator(".toolbar [data-act=citeSelected]").click()
        page.wait_for_function("document.querySelectorAll('#tab-sentence .card [data-act=sel]:checked').length === 0")
        click_sentence(page, OTHER)
        click_sentence(page, SENT)
        assert ticked() == []
        assert not errors, errors
        browser.close()


def test_e2e_live_selection(server):
    """Marking part of a sentence shows live suggestions for exactly that text; cite after the selection (single and
    ticked, merged into one \\cite), add as a span suggestion."""
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server["url"])
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "03.tex")
        page.wait_for_function("cm.getValue().includes('Layered crystals as input')")
        page.wait_for_selector(".card")
        line = click_sentence(page, SENT)
        before = page.evaluate("(l) => cm.getLine(l)", line)
        phrase = "dilution refrigerators"           # mid-sentence: no \\cite right after it in the fixture
        a = before.index(phrase)
        page.evaluate("(x) => { cm.focus(); cm.setSelection({line: x[0], ch: x[1]}, {line: x[0], ch: x[2]}); }",
                      [line, a, a + len(phrase)])
        page.wait_for_selector(".sel-live .sl-text")
        assert phrase in page.locator(".sel-live .sl-text").inner_text()
        page.wait_for_selector(".sel-live .sl-card", timeout=20000)
        assert "not rated" in page.locator(".sel-live .sl-status").inner_text()
        k1 = page.locator(".sel-live .sl-card .key").nth(0).inner_text()
        page.locator(".sel-live .sl-card").nth(0).locator("[data-act=selCite]").click()
        page.wait_for_function("(a) => cm.getLine(a[0]) !== a[1]", arg=[line, before])
        after = page.evaluate("(l) => cm.getLine(l)", line)
        assert re.search(re.escape(phrase) + r"~\\cite\{" + re.escape(k1) + r"\}", after), after
        # tick two more -> one merged \cite right after the selection
        keys = []
        for i in (1, 2):
            card = page.locator(".sel-live .sl-card").nth(i)
            keys.append(card.locator(".key").inner_text())
            card.locator("[data-act=selTick]").check()
        page.wait_for_selector(".sel-live [data-act=selCiteTicked]")
        assert "Cite 2 ticked" in page.locator(".sel-live [data-act=selCiteTicked]").inner_text()
        page.locator(".sel-live [data-act=selCiteTicked]").click()
        page.wait_for_function("(a) => cm.getLine(a[0]) !== a[1]", arg=[line, after])
        after2 = page.evaluate("(l) => cm.getLine(l)", line)
        m = re.search(re.escape(phrase) + r"~\\cite\{([^}]*)\}", after2)
        assert m and m.group(1).split(",") == [k1] + keys, after2
        # add as span suggestion -> a lasting card in the span group of the selection
        k4 = page.locator(".sel-live .sl-card .key").nth(3).inner_text()
        page.locator(".sel-live .sl-card").nth(3).locator("[data-act=selAdd]").click()
        page.wait_for_selector(f'#tab-sentence .group:has(.span-t:text-is("{phrase}")) .card:has(.key:text-is("{k4}"))')
        # close
        page.locator(".sel-live [data-act=selClose]").click()
        page.wait_for_function("!document.querySelector('.sel-live')")
        assert not errors, errors
        browser.close()


def test_e2e_paste_bibtex(server):
    """+ BibTeX: paste, check (proposed key), add to references.bib and cite at the end of the current sentence."""
    from citeditor.bib import split_entries
    bib = server["tex"].parent / "references.bib"
    if "Paloma2011" in split_entries(bib.read_text()):
        bib.write_text(bib.read_text().replace(split_entries(bib.read_text())["Paloma2011"], ""))
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server["url"])
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "03.tex")
        page.wait_for_function("cm.getValue().includes('Layered crystals as input')")
        page.wait_for_selector(".card")
        line = click_sentence(page, SENT)
        before = page.evaluate("(l) => cm.getLine(l)", line)
        page.locator("#pasteBib").click()
        page.fill("#dlgForm textarea[name=bib]", """@article{paloma2011dilution,
  title={Dilution refrigerators for membrane samples},
  author={Paloma, Ines}, journal={Synthetic Instruments Book}, volume={7}, pages={11--29}, year={2011}
}""")
        page.click("#dlgForm button[value=ok]")
        page.wait_for_selector("#dlgForm .pb-item")
        assert page.input_value("#dlgForm input[name=key0]") in ("Paloma2011", "Paloma2011a")
        key = page.input_value("#dlgForm input[name=key0]")
        page.screenshot(path=str(ARTIFACTS / "e2e_paste_bibtex.png"))
        page.check("#dlgForm input[name=cite][value=end]")
        page.click("#dlgForm button[value=ok]")
        page.wait_for_function("(a) => cm.getLine(a[0]) !== a[1]", arg=[line, before])
        after = page.evaluate("(l) => cm.getLine(l)", line)
        assert key in after[after.rindex("\\cite"):] and after.rstrip().endswith("}."), after
        assert key in split_entries(bib.read_text())
        assert not page.locator("#dlg[open]").count()
        assert not errors, errors
        browser.close()


def test_e2e_autosave(server):
    """Edits are saved ~1.5 s after typing stops (one backup per 5 min), the switch turns it off, and a file changed on
    disk pauses auto-save instead of overwriting it."""
    tex = server["tex"] / "05_conclusion.tex"
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server["url"])
        page.wait_for_function("window.cm && document.querySelector('#file option')")
        page.select_option("#file", "05_conclusion.tex")
        page.wait_for_function("cm.getValue().includes('Long-term stability of the samples')")   # 05 loaded
        page.wait_for_timeout(300)
        assert page.is_checked("#autosave")
        orig = tex.read_text()

        def type_at_end(s):
            page.evaluate("(s) => { cm.focus(); const n = cm.lastLine(); cm.replaceRange(s, {line: n, ch: cm.getLine(n).length}); }", s)

        # 1) typing -> saved without pressing Save
        type_at_end("\nAuto-saved sentence one.")
        page.wait_for_function("document.querySelector('#dirty').hidden", timeout=8000)
        assert tex.read_text().rstrip().endswith("Auto-saved sentence one.")
        type_at_end("\nAuto-saved sentence two.")
        page.wait_for_function("document.querySelector('#dirty').hidden", timeout=8000)
        page.wait_for_timeout(300)
        assert "Auto-saved sentence two." in tex.read_text()
        backups = list((server["db"].parent / "backups").glob("05_conclusion.*.tex"))
        assert len(backups) == 1 and backups[0].read_text() == orig     # one backup: the version before the first save

        # 2) switch off -> not saved; on again -> saved
        page.uncheck("#autosave")
        type_at_end("\nNot auto-saved.")
        page.wait_for_timeout(2500)
        assert "Not auto-saved." not in tex.read_text()
        assert page.inner_text("#dirty") == "unsaved" and not page.is_hidden("#dirty")
        page.check("#autosave")
        page.wait_for_function("document.querySelector('#dirty').hidden", timeout=8000)
        assert "Not auto-saved." in tex.read_text()

        # 3) changed on disk -> auto-save pauses, nothing is overwritten
        external = tex.read_text() + "\n% edited in another editor\n"
        tex.write_text(external)
        type_at_end("\nTyped after the external edit.")
        page.wait_for_selector("#banner:not([hidden])", timeout=8000)
        assert "auto-save is paused" in page.inner_text("#banner")
        assert "not saved" in page.inner_text("#dirty")
        type_at_end(" More typing.")
        page.wait_for_timeout(2500)
        assert tex.read_text() == external
        assert not errors, errors
        browser.close()
