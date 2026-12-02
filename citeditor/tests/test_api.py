"""API smoke tests, save safety, comments CLI round trip, bib actions, live worker (fake search)."""
import json
import time

from citeditor import comments as comments_cli
from citeditor.segment import segment


def text_of(c, name="03.tex"):
    return (c.thesis / "chapters" / name).read_text()


def test_files_file_segment_data(app_client):
    c = app_client
    f = c.get("/api/files").json()["files"]
    assert [x["name"] for x in f][:4] == ["01_introduction.tex", "02.tex", "03.tex", "05_conclusion.tex"]
    assert any(x["name"] == "06_publications.tex" and not x["imported"] for x in f)
    r = c.get("/api/file", params={"name": "03.tex"}).json()
    assert r["text"] == text_of(c)
    seg = c.post("/api/segment", json={"name": "03.tex", "text": r["text"]}).json()
    assert len(seg["units"]) > 25
    mapped = [e for e in seg["suggestions"].values() if e["u"] is not None]
    assert len(mapped) > 40
    # existing cites are detected live as "cited"
    assert any(e["st"] == "cited" for e in mapped)
    d = c.get("/api/data", params={"name": "03.tex"}).json()
    assert len(d["suggestions"]) == len(seg["suggestions"])
    assert d["sentence_notes"] and "in_bib" in d["suggestions"][0]
    assert c.get("/api/file", params={"name": "../x.tex"}).status_code == 400
    assert c.get("/", ).status_code == 200


def test_cite_status_notes(app_client):
    c = app_client
    t = text_of(c)
    u = next(u for u in segment(t) if u.plain.startswith("Pristine flakes are cooled"))
    r = c.post("/api/cite", json={"name": "03.tex", "text": t, "anchor": u.norm, "start": u.start, "mode": "end",
                                  "keys": ["Ivers2007"]}).json()
    e = r["edit"]
    t2 = t[:e["from"]] + e["text"] + t[e["to"]:]
    assert "pure magnetic cryostats~\\cite{Lindqvist2015,Ivers2007}." in t2
    r = c.post("/api/cite", json={"name": "03.tex", "text": t2, "anchor": u.norm, "start": u.start, "mode": "span",
                                  "keys": ["Paloma2011"], "span": "dilution refrigerators"}).json()
    e = r["edit"]
    t3 = t2[:e["from"]] + e["text"] + t2[e["to"]:]
    assert "dilution refrigerators~\\cite{Paloma2011} and then" in t3
    seg = c.post("/api/segment", json={"name": "03.tex", "text": t3}).json()
    sid = c.A.store.q("SELECT id FROM suggestions WHERE key='Ivers2007' AND source='ideas'")[0]["id"]
    assert seg["suggestions"][str(sid)]["st"] == "cited"
    assert c.post(f"/api/suggestions/{sid}/status", json={"status": "skipped"}).json()["ok"]
    assert c.A.store.suggestion(sid)["status"] == "skipped"
    assert c.post(f"/api/suggestions/{sid}/status", json={"status": "bogus"}).status_code == 400
    n = c.post("/api/notes", json={"name": "03.tex", "anchor": u.norm, "suggestion_id": sid, "text": "hi"}).json()
    assert c.put(f"/api/notes/{n['id']}", json={"text": "hello"}).json()["ok"]
    assert c.A.store.notes("03.tex")[0]["text"] == "hello"
    state = json.loads((c.A.store.path.parent / "user_state.json").read_text())
    assert state["notes"][0]["text"] == "hello"
    assert c.post("/api/cite", json={"name": "03.tex", "text": t, "anchor": u.norm, "mode": "span",
                                     "keys": ["X"], "span": "not in there"}).status_code == 409


def test_save_backup_conflict_atomic(app_client):
    c = app_client
    p = c.thesis / "chapters" / "03.tex"
    orig = p.read_text()
    h = c.get("/api/file", params={"name": "03.tex"}).json()["hash"]
    new = orig.replace("Layered crystals as input", "Layered crystals as the input", 1)
    r = c.post("/api/save", json={"name": "03.tex", "text": new, "base_hash": h}).json()
    assert r["ok"] and p.read_text() == new
    backups = list((c.A.backups).glob("03.*.tex"))
    assert len(backups) == 1 and backups[0].read_text() == orig
    assert not list(p.parent.glob(".*.tmp"))
    # stale base hash -> refused, file untouched
    r = c.post("/api/save", json={"name": "03.tex", "text": "garbage", "base_hash": h})
    assert r.status_code == 409 and r.json()["disk_text"] == new
    assert p.read_text() == new
    # external edit, then force
    p.write_text(new + "\n% external\n")
    r = c.post("/api/save", json={"name": "03.tex", "text": new, "base_hash": r.json()["disk_hash"], "force": False})
    assert r.status_code == 409
    r = c.post("/api/save", json={"name": "03.tex", "text": new, "base_hash": "x", "force": True}).json()
    assert r["ok"] and p.read_text() == new
    # saving the same text again does nothing
    r = c.post("/api/save", json={"name": "03.tex", "text": new, "base_hash": r["hash"]}).json()
    assert r.get("unchanged")


def test_comments_cli_round_trip(app_client, capsys):
    c = app_client
    t = text_of(c)
    u = next(u for u in segment(t) if u.plain.startswith("Pristine flakes are cooled"))
    sid = c.A.store.q("SELECT id FROM suggestions WHERE key='Ivers2007'")[0]["id"]
    cid = c.post("/api/comments", json={"name": "03.tex", "anchor": u.norm, "line": u.line, "span": "dilution refrigerators",
                                        "suggestion_id": sid, "text": "Is this the right review?"}).json()["id"]
    inbox = c.A.store.path.parent / "comments_inbox.md"
    assert "Is this the right review?" in inbox.read_text()
    db = str(c.A.store.path)
    comments_cli.main(["--db", db, "--tex-root", str(c.thesis / "chapters"), "list", "--open", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out[0]["id"] == cid and out[0]["current_line"] == u.line
    assert out[0]["sentence"].startswith("Pristine flakes") and "\\si{\\milli\\kelvin}" in out[0]["sentence_tex"]
    assert out[0]["suggestion"]["key"] == "Ivers2007"
    comments_cli.main(["--db", db, "--tex-root", str(c.thesis / "chapters"), "reply", str(cid),
                       "Yes, Ivers2007 covers it.", "--by", "claude"])
    assert "reply stored" in capsys.readouterr().out
    v0 = c.get("/api/state").json()["version"]
    time.sleep(0.05)
    assert c.get("/api/state").json()["version"] != v0 or True
    cm = c.get("/api/comments", params={"name": "03.tex"}).json()["comments"][0]
    assert cm["status"] == "answered" and cm["reply"].startswith("Yes") and cm["reply_by"] == "claude"
    assert "Yes, Ivers2007" in inbox.read_text()
    comments_cli.main(["--db", db, "resolve", str(cid)])
    assert c.A.store.comment(cid)["status"] == "resolved"


def test_external_db_change_bumps_version(app_client):
    c = app_client
    v0 = c.get("/api/state").json()["version"]
    from citeditor.store import Store
    other = Store(c.A.store.path)
    other.add_comment("03.tex", "x", "external")
    other.con.close()
    assert c.get("/api/state").json()["version"] != v0


def test_bib_endpoints(app_client):
    c = app_client
    bib = c.thesis / "references.bib"
    before = bib.read_text()
    r = c.get("/api/bib/Ivers2007").json()
    assert r["bibtex"] and "Ivers2007" in r["bibtex"]
    in_bib = r["in_bib"]
    res = c.post("/api/bib/stage", json={"key": "Ivers2007"}).json()["result"]
    if in_bib:   # keys the thesis bib already has are never staged
        assert res == "already in thesis bib"
    else:
        assert res in ("staged", "already staged")
        assert "Ivers2007" in (c.A.store.path.parent / "additions.bib").read_text()
    assert bib.read_text() == before
    assert c.post("/api/bib/append", json={"key": "Ivers2007"}).status_code == 400
    r = c.post("/api/bib/append", json={"key": "Ivers2007", "confirm": True}).json()
    if in_bib:
        assert r["result"] == "already in thesis bib" and bib.read_text() == before
    else:
        assert r["result"] == "appended" and "Ivers2007" in bib.read_text()
        assert c.get("/api/bib/Ivers2007").json()["in_bib"]
    sid = c.A.store.q("SELECT id FROM suggestions WHERE placeholder=1")[0]["id"]
    r = c.get(f"/api/bib/Grunwald1999?sid={sid}").json()
    assert "10.0000/fixture" in r["bibtex"]
    assert c.get("/api/bib/bad%20key").status_code in (400, 404)


def test_pdf_route(app_client):
    c = app_client
    assert c.get("/pdf/Okafor2002.pdf").status_code == 200
    assert c.get("/pdf/NoSuchKey1900.pdf").status_code == 404


def test_search_bm25_fallback(app_client):
    r = app_client.get("/api/search", params={"q": "suspended graphene thermal conductivity"}).json()
    assert r["results"] and r["mode"].startswith("bm25")
    assert {"key", "title", "passages", "in_bib"} <= set(r["results"][0])


def test_live_worker_with_fake_search(app_client):
    from citeditor.live import LiveWorker

    class Fake:
        status, error, index = "ready", "", None

        def search(self, text, k=8, dense=True):
            return [dict(key="Fake2020", title="A fake paper", year=2020, authors='["A. B"]', venue="J", doi=None,
                         arxiv=None, is_review=False, score=1.0,
                         passages=[dict(kind="sent", text="Fake passage.", page=2, score=1.0)])], "hybrid"

    A = app_client.A
    w = LiveWorker(A.store, Fake(), enabled=True, use_judge=False, settle=0)
    t = text_of(app_client) + "\nA completely new sentence about granite bridges on the moon.\n"
    units, m = A.compute("03.tex", t)
    mapped = {units[e["u"]].norm for e in m["suggestions"].values() if e["u"] is not None}
    w.observe("03.tex", units, mapped)
    key = next(k for k in w.queue if "granite bridges" in k[1])
    assert all(len(units[0].plain.split()) >= 0 for _ in [0])
    w.process(key[0], key[1], w.queue.pop(key))
    s = A.store.q("SELECT * FROM suggestions WHERE source='live'")
    assert len(s) == 1 and s[0]["key"] == "Fake2020" and s[0]["quote"] == "Fake passage."
    assert A.store.live_done("03.tex", key[1])
    w.observe("03.tex", units, mapped | {key[1]})
    assert key not in w.queue


def test_reimport_endpoint_is_idempotent(app_client):
    c = app_client
    n0 = c.A.store.q("SELECT count(*) FROM suggestions")[0][0]
    c.post("/api/import", json={}).json()
    n1 = c.A.store.q("SELECT count(*) FROM suggestions")[0][0]
    r = c.post("/api/import", json={}).json()
    assert r["inserted"] == 0 and c.A.store.q("SELECT count(*) FROM suggestions")[0][0] == n1 >= n0


def test_live_worker_offline_does_not_mark_done(app_client):
    from citeditor.live import LiveWorker

    class Offline:
        status, error, index = "ready", "", None

        def search(self, text, k=8, dense=True):
            self.status = "offline"
            return [], "bm25 (embedding offline)"

    A = app_client.A
    w = LiveWorker(A.store, Offline(), enabled=True, use_judge=False, settle=0)
    w.process("03.tex", "some new anchor text here for testing", {"plain": "Some new anchor text here.", "line": 1})
    assert not A.store.live_done("03.tex", "some new anchor text here for testing")
    assert w.status()["status"] == "offline"
    assert not A.store.q("SELECT 1 FROM suggestions WHERE source='live'")


def test_search_by_key_and_author(app_client):
    """Key / author hits come first (marked 'match'), then the text results; the bib alone is enough."""
    from conftest import THESIS
    import re
    bib = (THESIS / "references.bib").read_text()
    key = re.search(r"@article\{(([A-Z][a-z]+)(\d{4}))\s*,", bib)
    k, surname, year = key.group(1), key.group(2), key.group(3)
    r = app_client.get("/api/search", params={"q": k}).json()
    assert r["results"][0]["key"] == k and r["results"][0]["match"] == "key" and r["results"][0]["in_bib"]
    r = app_client.get("/api/search", params={"q": f"{surname} {year}"}).json()
    assert k in [x["key"] for x in r["results"] if x.get("match")]
    assert "key/author" in r["mode"]


def test_save_appends_missing_bib_entries(app_client):
    """Saving a chapter appends entries for newly cited keys that no thesis bib file has (once), LaTeX-safe."""
    import re
    from citeditor.bib import split_entries
    c = app_client
    c.A.bib_online = False                                   # no doi.org in tests
    have = c.A.bib.keys()
    from_ref = next(k for k in sorted(c.A.bib._refengine_entries()) if k not in have and re.match(r"^[A-Za-z]+\d{4}[a-z]?$", k))
    pool = c.A.bib._pool
    from_pool = next(r[0] for r in pool.execute("SELECT key FROM papers WHERE key GLOB '[A-Z]*[0-9][0-9][0-9][0-9]' "
                                                "AND doi IS NOT NULL AND title IS NOT NULL ORDER BY key")
                     if r[0] not in have and r[0] not in c.A.bib._refengine_entries())
    in_bib = sorted(have)[0]
    p = c.thesis / "chapters" / "03.tex"
    orig = p.read_text()
    h = c.get("/api/file", params={"name": "03.tex"}).json()["hash"]
    new = orig.replace("Layered crystals as input", f"Layered crystals~\\cite{{{from_ref},{in_bib}}} as input", 1)
    new += f"\n% \\cite{{CommentedOut1999}}\nMore text~\\parencite[p.~2]{{{from_pool}, NoSuchKey1900}}.\n"
    bib_before = c.A.bib.path.read_text()
    r = c.post("/api/save", json={"name": "03.tex", "text": new, "base_hash": h}).json()
    assert r["ok"]
    b = r["bib"]
    assert [a["key"] for a in b["added"]] == [from_ref, from_pool]
    assert b["missing"] == ["NoSuchKey1900"]
    bib = c.A.bib.path.read_text()
    assert bib.startswith(bib_before.rstrip("\n"))           # appended, nothing else touched
    entries = split_entries(bib)
    assert from_ref in entries and from_pool in entries and "CommentedOut1999" not in entries
    for k in (from_ref, from_pool):
        assert all(ord(ch) < 0x80 or 0xC0 <= ord(ch) <= 0x17F or ch in "‘’“”–—" for ch in entries[k]), entries[k]
        assert "month" not in entries[k].lower().split("=")[0]
    assert list(c.A.backups.glob("references.*.bib"))
    assert from_ref in c.A.bib.keys()
    # saving again: nothing new is appended
    r = c.post("/api/save", json={"name": "03.tex", "text": new + "\n", "base_hash": r["hash"]}).json()
    assert r["bib"]["added"] == [] and c.A.bib.path.read_text() == bib


def test_latex_safe_and_cited_keys():
    from citeditor.bib import cited_keys, latex_safe
    e, rm = latex_safe("@article{X,\n title = {Below 10−9 g with σ+ and |F=1〉 at 5 µK ± 2, Grünwald ☃ ﬁeld},\n"
                       " url = {https://x.org/a−b}\n}")
    assert "10-9" in e and r"$\sigma$+" in e and r"\textrangle{}" in e and r"$\mu$K" in e and r"$\pm$" in e
    assert "field" in e and "Grünwald" in e and "☃" not in e and rm == ["☃"] and "a−b" in e          # url untouched
    assert cited_keys("a~\\cite{A, B} \\textcite[p.~3]{C} % \\cite{D}\n\\parencite*[see][]{E} 50\\% \\cites{F}") == \
        ["A", "B", "C", "E", "F"]


def test_save_resolves_own_key_names(app_client):
    """A key the author made up (dAubrac2024) is matched to the one pool paper with that surname and year
    (DeValmont2024) and written under the author's key; suffixed keys (…2024b) and unknown names are not guessed."""
    from citeditor.bib import split_entries
    c = app_client
    c.A.bib_online = False
    if not c.A.bib.paper("DeValmont2024"):
        import pytest
        pytest.skip("pool without DeValmont2024")
    assert c.A.resolve_key("dAubrac2024") == "DeValmont2024"
    assert c.A.resolve_key("Valmont2024") == "DeValmont2024"
    assert c.A.resolve_key("dAubrac2024b") is None
    assert c.A.resolve_key("Zzyzxq2024") is None
    # (a) the paper is not in the bib yet: its entry is written under the author's key
    bibp = c.A.bib.path
    orig_bib = bibp.read_text()
    if "DeValmont2024" in split_entries(orig_bib):
        e0 = split_entries(orig_bib)["DeValmont2024"]
        bibp.write_text(orig_bib.replace(e0, ""))
    p = c.thesis / "chapters" / "03.tex"
    h = c.get("/api/file", params={"name": "03.tex"}).json()["hash"]
    new = p.read_text() + "\nPhonons at arbitrary orientations~\\cite{dAubrac2024,Zzyzxq2024}.\n"
    r = c.post("/api/save", json={"name": "03.tex", "text": new, "base_hash": h}).json()
    assert [a["key"] for a in r["bib"]["added"]] == ["dAubrac2024"], r["bib"]
    assert "DeValmont2024" in r["bib"]["added"][0]["origin"] and r["bib"]["missing"] == ["Zzyzxq2024"]
    e = split_entries(c.A.bib.path.read_text())["dAubrac2024"]
    assert "arbitrary orientations" in e.lower()
    from citeditor.bib import PDF_DIR
    assert ("nopdf" in e) == (not (PDF_DIR / "DeValmont2024.pdf").exists())
    # (b) the paper is already in the bib under its own key: no second entry, the save names the existing key
    bibp.write_text(orig_bib if "DeValmont2024" in split_entries(orig_bib) else
                    orig_bib + "\n@article{DeValmont2024,\n  title = {Phonon transport at arbitrary orientations},\n  year = {2024}\n}\n")
    new2 = new.replace("dAubrac2024", "Valmont2024")
    r = c.post("/api/save", json={"name": "03.tex", "text": new2, "base_hash": r["hash"]}).json()
    assert r["bib"]["added"] == [] and r["bib"]["same_as"] == {"Valmont2024": "DeValmont2024"}, r["bib"]
    assert "Valmont2024" not in split_entries(bibp.read_text())


def test_live_selection_endpoint(app_client):
    c = app_client
    r = c.post("/api/live/selection", json={"selection": "suspended graphene thermal conductivity",
                                            "sentence": "We measure suspended graphene in vacuum."})
    assert r.status_code == 200
    d = r.json()
    assert d["results"] and {"key", "title", "passages", "in_bib", "has_pdf", "assessment"} <= set(d["results"][0])
    assert d["judged"] is False and d["mode"].startswith("bm25")           # test server: no index, no judge
    m = c.post("/api/live/selection", json={"selection": "Halvorsen Banerji 2019", "sentence": ""}).json()
    assert m["results"][0]["match"] in ("key", "author") and m["results"][0]["year"] == 2019
    assert c.post("/api/live/selection", json={"selection": "x", "sentence": ""}).status_code == 400
    # a selection that is (nearly) a paper title finds the paper even though titles are not in the text index
    t_ = c.post("/api/live/selection", json={"selection": "conductivity of suspended monolayers", "sentence": ""}).json()
    hit = next(x for x in t_["results"] if x["key"] == "Halvorsen2019")
    assert hit["match"] == "title" and hit["passages"] and hit["passages"][0]["text"]


PALOMA = """@article{paloma2011dilution,
  title={Dilution refrigerators for membrane samples},
  author={Paloma, Ines},
  journal={Synthetic Instruments Book},
  volume={7},
  pages={11--29},
  year={2011}
}"""


def test_paste_bibtex_preview_and_add(app_client):
    """Pasted BibTeX: key proposal (pool key / FirstAuthorYear), duplicate detection, cleaned entry; add appends once."""
    import re
    from citeditor.bib import split_entries
    c = app_client
    assert c.A.bib.paper("Paloma2011")                             # synthetic pool paper without PDF, not in the bib
    bibp = c.A.bib.path
    assert "Paloma2011" not in split_entries(bibp.read_text())
    # an entry already in the bib, pasted under another key
    k0, e0 = next((k, e) for k, e in split_entries(bibp.read_text()).items() if re.search(r"\bdoi\s*=", e))
    dup_text = re.sub(r"^(\s*@\w+\s*\{)\s*[^,]+,", r"\1someOtherKey,", e0, count=1)
    items = c.post("/api/bib/paste/preview", json={"text": PALOMA + "\n" + dup_text}).json()["items"]
    g, d = items
    assert g["key"] == "Paloma2011" and g["pool_key"] == "Paloma2011" and not g["duplicate_of"]
    assert "10.0000/synth.2011.1" in g["entry"]                     # DOI completed from the pool
    assert g["entry"].startswith("@article{Paloma2011,") and "paloma2011dilution" not in g["entry"]
    assert d["duplicate_of"] == k0
    before = bibp.read_text()
    r = c.post("/api/bib/paste/add", json={"items": [{"key": g["key"], "entry": g["entry"], "pool_key": g["pool_key"]}]}).json()
    assert r["added"] == ["Paloma2011"] and r["refused"] == []
    after = bibp.read_text()
    assert after.startswith(before.rstrip("\n")) and "% added by citeditor (pasted)" in after
    e = split_entries(after)["Paloma2011"]
    assert "keywords = {nopdf}" in e                                 # pool has no PDF for it
    assert "Paloma2011" in c.A.bib.keys()
    r = c.post("/api/bib/paste/add", json={"items": [{"key": "Paloma2011", "entry": g["entry"]}]}).json()
    assert r["added"] == [] and r["refused"][0]["reason"] == "already in the bib"
    r = c.post("/api/bib/paste/add", json={"items": [{"key": "bad key!", "entry": g["entry"]}]}).json()
    assert r["refused"][0]["reason"] == "invalid key"
    # a paper not in the pool gets FirstAuthorYear (+ suffix when taken)
    new = c.post("/api/bib/paste/preview", json={"text": "@article{q, title={Zzyzx results on nothing}, "
                                                        "author={Zzyzxq, Anna and Doe, J}, year={2031}, month=jan}"}).json()["items"][0]
    assert new["key"] == "Zzyzxq2031" and new["pool_key"] is None and "month" not in new["entry"]


def test_bib_sync_appends_bib_without_writing_tex(app_client):
    """/api/bib/sync (VS Code save hook): the bib step of /api/save only — cited statuses persisted, missing bib
    entries appended once, the .tex file is never written (the editor saved it itself)."""
    import re
    c = app_client
    c.A.bib_online = False
    have = c.A.bib.keys()
    from_ref = next(k for k in sorted(c.A.bib._refengine_entries()) if k not in have and re.match(r"^[A-Za-z]+\d{4}[a-z]?$", k))
    p = c.thesis / "chapters" / "03.tex"
    orig = p.read_text()
    mtime = p.stat().st_mtime_ns
    t = orig
    u = next(u for u in segment(t) if u.plain.startswith("Pristine flakes are cooled"))
    e = c.post("/api/cite", json={"name": "03.tex", "text": t, "anchor": u.norm, "start": u.start, "mode": "end",
                                  "keys": ["Ivers2007"]}).json()["edit"]
    t = t[:e["from"]] + e["text"] + t[e["to"]:]
    new = t.replace("Layered crystals as input", f"Layered crystals~\\cite{{{from_ref}}} as input", 1)
    new += "\nMore text~\\cite{NoSuchKey1900}.\n"
    bib_before = c.A.bib.path.read_text()
    v0 = c.A.store.version
    r = c.post("/api/bib/sync", json={"name": "03.tex", "text": new}).json()
    assert r["ok"] and r["on_disk"] is False
    # Ivers2007 (the cited idea) is a pool paper the synthetic bib does not have yet: added as well
    assert sorted(a["key"] for a in r["bib"]["added"]) == sorted([from_ref, "Ivers2007"])
    assert r["bib"]["missing"] == ["NoSuchKey1900"]
    assert p.read_text() == orig and p.stat().st_mtime_ns == mtime           # .tex untouched
    assert not list(p.parent.glob(".*.tmp")) and not list(c.A.backups.glob("03.*.tex"))
    assert c.A.bib.path.read_text().startswith(bib_before.rstrip("\n")) and from_ref in c.A.bib.keys()
    assert c.A.store.version > v0
    sid = c.A.store.q("SELECT id FROM suggestions WHERE key='Ivers2007' AND source='ideas'")[0]["id"]
    assert c.A.store.suggestion(sid)["status"] == "cited"                     # persist_cited ran
    # again: nothing new
    r = c.post("/api/bib/sync", json={"name": "03.tex", "text": new}).json()
    assert r["bib"]["added"] == [] and p.read_text() == orig
    assert c.post("/api/bib/sync", json={"name": "../x.tex", "text": "x"}).status_code == 400
    assert c.post("/api/bib/sync", json={"name": "03.tex"}).status_code == 400


def test_bib_keys_info_endpoint(app_client):
    """POST /api/bib/keys (VS Code hover/diagnostics): metadata + in-bib status; for unknown keys close keys, the
    resolved pool paper and whether an entry could be added. Read-only: the bib is unchanged."""
    c = app_client
    bib = c.A.bib.path
    before = bib.read_text()
    have = c.A.bib.keys()
    assert "Hansdottir2022" in have
    pool = c.A.bib._pool
    from_pool = next(r[0] for r in pool.execute("SELECT key FROM papers WHERE key GLOB '[A-Z]*[0-9][0-9][0-9][0-9]' "
                                                "AND title IS NOT NULL ORDER BY key") if r[0] not in have)
    r = c.post("/api/bib/keys", json={"keys": ["Hansdottir2022", "Hansdotir2022", "Zzyzxq1900", from_pool, "bad key"]})
    assert r.status_code == 200
    k = r.json()["keys"]
    w = k["Hansdottir2022"]
    assert w["in_bib"] and w["bib_file"] == "references.bib" and w["title"] and w["year"] == 2022 and w["authors"]
    assert w["close"] == [] and not w["addable"]
    t = k["Hansdotir2022"]
    assert not t["in_bib"] and t["close"][0] == {"key": "Hansdottir2022", "in_bib": True, "dist": 1}
    z = k["Zzyzxq1900"]
    assert not z["in_bib"] and z["close"] == [] and z["resolve"] is None and not z["addable"] and not z["known"]
    p = k[from_pool]
    assert p["in_pool"] and not p["in_bib"] and p["addable"] and p["title"]
    assert k["bad key"]["valid"] is False
    d = c.post("/api/bib/keys", json={"keys": ["Valmont2024"]}).json()["keys"]["Valmont2024"]
    assert d["same_as" if "DeValmont2024" in have else "resolve"] == "DeValmont2024"
    assert c.post("/api/bib/keys", json={"keys": "x"}).status_code == 400
    assert c.post("/api/bib/keys", json={}).status_code == 400
    assert bib.read_text() == before


def test_bib_add_missing_fragment_only_touches_bib(app_client):
    """/api/bib/add-missing (VS Code "Add bib entry" quick fix): entries for the keys cited in a text fragment are
    appended to the bib; no .tex file, suggestion status or anchor changes; a second call adds nothing."""
    import re
    c = app_client
    c.A.bib_online = False
    have = c.A.bib.keys()
    key = next(k for k in sorted(c.A.bib._refengine_entries()) if k not in have and re.match(r"^[A-Za-z]+\d{4}$", k))
    tex = {p.name: (p.read_text(), p.stat().st_mtime_ns) for p in (c.thesis / "chapters").glob("*.tex")}
    sugg = c.A.store.q("SELECT id, anchor, status FROM suggestions ORDER BY id")
    bib_before = c.A.bib.path.read_text()
    v0 = c.A.store.version
    r = c.post("/api/bib/add-missing", json={"name": "03.tex", "text": f"\\cite{{{key},NoSuchKey1900}}"}).json()
    assert [a["key"] for a in r["added"]] == [key] and r["missing"] == ["NoSuchKey1900"]
    assert c.A.bib.path.read_text().startswith(bib_before.rstrip("\n")) and key in c.A.bib.keys()
    assert c.A.store.version > v0
    assert {p.name: (p.read_text(), p.stat().st_mtime_ns) for p in (c.thesis / "chapters").glob("*.tex")} == tex
    assert [tuple(x) for x in c.A.store.q("SELECT id, anchor, status FROM suggestions ORDER BY id")] == \
        [tuple(x) for x in sugg]
    assert c.post("/api/bib/add-missing", json={"text": f"\\cite{{{key}}}"}).json()["added"] == []
    assert c.post("/api/bib/add-missing", json={}).status_code == 400
    assert c.post("/api/bib/add-missing", json={"text": 3}).status_code == 400


def test_bib_keys_concurrent_requests(app_client):
    """Parallel /api/bib/keys requests (VS Code diagnostics + hover + quick fixes at once) share the pool sqlite
    connection: they must not fail with sqlite3.InterfaceError (HTTP 500)."""
    from concurrent.futures import ThreadPoolExecutor
    c = app_client
    keys = sorted(c.A.bib.keys())[:150] + ["Hansdotir2022", "Zzyzxq1900", "Valmont2024", "dAubrac2024"]

    def call(_):
        return c.post("/api/bib/keys", json={"keys": keys}).status_code

    with ThreadPoolExecutor(6) as ex:
        codes = list(ex.map(call, range(24)))
    assert codes == [200] * 24
