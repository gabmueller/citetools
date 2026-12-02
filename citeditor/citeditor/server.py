"""FastAPI server: serves the single-page editor and its JSON API (localhost only)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import cite as citemod
from .anchor import resolve
from .bib import Bib, cited_keys, pool_con
from . import feedback as fbmod
from .comments import contexts, write_inbox
from .importer import chapters
from .live import LiveWorker, Searcher, analyse_selection
from .metasearch import MetaSearch
from .segment import Unit, find_span, segment, unit_at
from .store import DATA, REF_DATA, ROOT, TZ, Store

STATIC = ROOT / "static"
PDF_DIR = REF_DATA / "pdf"
BACKUP_EVERY = float(os.environ.get("CITEDITOR_BACKUP_EVERY", "300"))   # seconds between tex backups of one file
KEY_RE = re.compile(r"^[A-Za-z0-9_.:+\-]{1,80}$")


def req(body: dict, key: str):
    """A required field of a JSON body; a missing one is the client's error (400), not a server error."""
    if not isinstance(body, dict) or body.get(key) is None:
        raise HTTPException(400, f"missing field '{key}'")
    return body[key]


def sha(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


class App:
    def __init__(self, tex_root: Path, bib_path: Path, db: Path | None = None, live: bool = True,
                 judge: bool = True, backups: Path | None = None, log=print):
        self.tex_root = Path(tex_root)
        self.store = Store(db)
        self.store.meta_set("tex_root", str(self.tex_root))
        self.backups = Path(backups or self.store.path.parent / "backups")
        self.bib = Bib(bib_path, additions=self.store.path.parent / "additions.bib", backups=self.backups)
        self.searcher = Searcher(log=log)
        self.bib_lock = threading.Lock()
        self.sel_lock = threading.Lock()
        self.bib_online = os.environ.get("CITEDITOR_BIB_OFFLINE") != "1"
        self.meta = MetaSearch(self.bib, pool_con())
        self.worker = LiveWorker(self.store, self.searcher, enabled=live, use_judge=judge, log=log)
        self.store.on_comments_change = self.inbox
        self.log = log
        self.seg_lock = threading.Lock()
        self.save_lock = threading.Lock()
        self._data_version = None
        if live:
            self.worker.start()

    # ------------------------------------------------------------------ files
    def resolve_key(self, key: str) -> str | None:
        """A cited key that is not a pool/bib key (e.g. 'dAubrac2024'): the one paper matching its surname and year,
        or None when there is no match or no clear winner."""
        m = re.match(r"^(.*?[A-Za-z])((?:1[89]|20)\d\d)$", key)   # plain Name+Year only: 'Smith2024b' is not guessed
        if not m:
            return None
        hits = [h for h in self.meta.search(f"{m.group(1)} {m.group(2)}", k=5)
                if h.get("year") == int(m.group(2)) and h.get("match") in ("key", "author")]
        if len(hits) == 1 or (len(hits) > 1 and hits[0]["score"] > hits[1]["score"]):
            return hits[0]["key"]
        return None

    def add_missing_bib(self, text: str) -> dict:
        """Append bib entries for keys cited in the saved text that no thesis bib file has yet (never fails the save)."""
        def fallback(key):
            r = self.store.q("SELECT * FROM suggestions WHERE key=? ORDER BY placeholder, id LIMIT 1", (key,))
            return dict(r[0]) if r else None
        try:
            with self.bib_lock:
                res = self.bib.add_missing(cited_keys(text), fallback=fallback, online=self.bib_online,
                                           resolve=self.resolve_key)
        except Exception as e:  # noqa: BLE001
            self.log(f"bib auto-append failed: {e}")
            return {"added": [], "missing": [], "removed_chars": {}, "error": str(e)}
        if res["added"]:
            self.log("bib: appended " + ", ".join(a["key"] for a in res["added"]))
        return res

    def key_info(self, keys: list[str]) -> dict:
        """Read-only facts about cited keys (VS Code hover + diagnostics): paper metadata (pool or bib), whether a thesis
        bib file has the key, and for keys no bib has: close keys (edit distance; bib keys first, then pool keys),
        the pool paper resolve_key() matches (resolve; same_as when that paper is already in the bib under its own
        key) and whether add_missing_bib could write an entry offline (addable). Nothing is written."""
        from rapidfuzz.distance import Levenshtein
        from rapidfuzz import process
        from .bib import _bib_lookup

        have, entries = self.bib._load()
        recs = self.meta._records()
        staged = self.bib.staged_keys()
        all_keys = sorted(set(recs) | have)

        def fb(k):
            r = self.store.q("SELECT * FROM suggestions WHERE key=? ORDER BY placeholder, id LIMIT 1", (k,))
            return dict(r[0]) if r else None

        out = {}
        for k in keys[:500]:
            if k in out:
                continue
            if not KEY_RE.match(k or ""):
                out[k] = {"key": k, "valid": False, "in_bib": False}
                continue
            r = recs.get(k) or {}
            try:
                authors = json.loads(r["authors"]) if str(r.get("authors") or "").startswith("[") else \
                    ([r["authors"]] if r.get("authors") else [])
            except ValueError:
                authors = [r["authors"]]
            info = {"key": k, "valid": True, "in_bib": k in have, "bib_file": entries[k][1][7:] if k in have else None,
                    "staged": k in staged, "in_pool": self.bib.paper(k) is not None, "known": bool(r),
                    "title": r.get("title"), "authors": authors, "year": r.get("year"), "venue": r.get("venue"),
                    "doi": r.get("doi"), "arxiv": r.get("arxiv"), "has_pdf": (PDF_DIR / f"{k}.pdf").exists(),
                    "close": [], "resolve": None, "same_as": None, "addable": False, "add_origin": None}
            if k not in have:
                maxd = 1 if len(k) <= 5 else 2 if len(k) <= 10 else 3
                lk = k.lower()
                close = []
                for cand, d, _i in process.extract(k, all_keys, scorer=Levenshtein.distance, score_cutoff=maxd,
                                                   limit=12):
                    if cand != k:
                        close.append((0 if cand.lower() == lk else d, cand not in have, cand))
                close.sort()
                info["close"] = [{"key": c, "in_bib": c in have, "dist": d} for d, _nb, c in close[:5]]
                k2 = self.resolve_key(k)
                if k2 and k2 != k:
                    info["same_as" if k2 in have else "resolve"] = k2
                e, origin = _bib_lookup(self.bib, k, fb(k), False)
                if not e and k2 and k2 != k and k2 not in have:
                    e, origin = _bib_lookup(self.bib, k2, fb(k2), False)
                    origin = f"matched pool paper {k2}; {origin}" if e else ""
                info["addable"], info["add_origin"] = bool(e), (origin or None) if e else None
            out[k] = info
        return out

    def files(self) -> list[dict]:
        ch = {v: k for k, v in chapters().items()}
        out = []
        for p in sorted(self.tex_root.glob("*.tex")):
            out.append({"name": p.name, "chapter": ch.get(p.name), "imported": p.name in ch})
        out.sort(key=lambda d: (d["chapter"] is None, d["chapter"] or 0, d["name"]))
        return out

    def path(self, name: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.tex", name or ""):
            raise HTTPException(400, "bad file name")
        p = self.tex_root / name
        if not p.exists():
            raise HTTPException(404, f"{name} not found")
        return p

    def inbox(self):
        write_inbox(self.store, self.tex_root)

    def check_external(self):
        """Bump the version when another process (comments CLI, importer) wrote to the db."""
        dv = self.store.q("PRAGMA data_version")[0][0]
        if self._data_version is not None and dv != self._data_version:
            self.store.bump()
        self._data_version = dv

    # ------------------------------------------------------------------ segmentation + mapping
    def compute(self, name: str, text: str, persist_anchors: bool = True,
                on_disk: bool = False) -> tuple[list[Unit], dict]:
        """Segment `text`, map every stored anchor to a current unit and (optionally) persist fuzzy re-anchors.

        Re-anchoring never merges: when several stored anchors fuzzily map to the same unit (two sentences joined,
        or a period deleted for a moment) the mapping is shown but not stored, so splitting them again or undo brings
        each back to its own sentence. An anchor that no longer matches exactly first tries its earlier anchors
        (history) for an exact match, so undo after a persisted reword or split restores the original anchor."""
        with self.seg_lock:
            units = segment(text)
            anchors = self.store.anchors(name)
            res = resolve(anchors, units)
            by_norm: dict[str, list[Unit]] = {}
            for u in units:
                by_norm.setdefault(u.norm, []).append(u)
            claimed = {m.unit.idx for m in res.values() if m.unit is not None and m.how == "exact"}
            # restore earlier anchors that match exactly again
            prior = self.store.prior_anchors(name)
            want: dict[str, list[str]] = {}
            for (a, h), m in res.items():
                if m.how == "exact":
                    continue
                for p in prior.get(a, []):
                    us = [u for u in by_norm.get(p, []) if u.idx not in claimed]
                    if us:
                        want.setdefault(p, []).append(a)
                        break
            restored: dict[str, Unit] = {}
            for p, olds in want.items():
                if len(olds) == 1:
                    u = min(by_norm[p], key=lambda x: abs(x.line - (dict(anchors).get(olds[0]) or x.line)))
                    restored[olds[0]] = u
                    claimed.add(u.idx)
            fuzzy_targets: dict[int, set] = {}
            for (a, h), m in res.items():
                if m.how == "fuzzy" and a not in restored and m.unit.idx not in claimed:
                    fuzzy_targets.setdefault(m.unit.idx, set()).add(a)
            amap: dict[str, dict] = {}
            hints = []
            for (a, h), m in res.items():
                if a in restored:
                    u = restored[a]
                    if persist_anchors:
                        self.store.reanchor(name, a, u.norm, u.line, 1.0, how="restore")
                        amap[u.norm] = {"u": u.idx, "how": "exact", "score": 1.0}
                    else:
                        amap[a] = {"u": u.idx, "how": "restore", "score": 1.0}
                    continue
                if m.unit is None or (m.how == "fuzzy" and m.unit.idx in claimed):
                    amap[a] = {"u": None, "how": "orphan"}
                    continue
                shared = m.how == "fuzzy" and len(fuzzy_targets.get(m.unit.idx, ())) > 1
                if m.how == "fuzzy" and persist_anchors and not shared:
                    self.store.reanchor(name, a, m.unit.norm, m.unit.line, m.score)
                    amap[m.unit.norm] = {"u": m.unit.idx, "how": "fuzzy", "score": round(m.score, 3)}
                else:
                    amap[a] = {"u": m.unit.idx, "how": "shared" if shared else m.how, "score": round(m.score, 3)}
                    if h != m.unit.line:
                        hints.append((a, m.unit.line))
            if hints and persist_anchors:
                self.store.set_line_hints(name, hints)
            if on_disk and persist_anchors:
                # `text` is what is saved on disk: live suggestions the user never touched whose sentence is gone
                # (typed and then undone or discarded) are dropped; live retrieval runs again if it comes back
                gone = [a for a, v in amap.items() if v.get("how") == "orphan"]
                if gone and self.store.purge_live(name, gone):
                    self.store.bump()
            smap = {}
            for s in self.store.suggestions(name):
                am = amap.get(s["anchor"])
                ui = am["u"] if am else None
                ent = {"u": ui, "st": s["status"]}
                if ui is not None:
                    u = units[ui]
                    if s["key"] in u.cites:
                        ent["st"] = "cited"
                    elif s["status"] == "cited":
                        ent["st"] = "open"
                    if s["span"]:
                        r = find_span(u.plain, s["span"])
                        ent["so"] = r is not None
                        if r:
                            ent["sp"] = list(r)
                            ent["sr"] = list(u.raw_range(*r))
                smap[s["id"]] = ent
            fmap = {}
            for f in self.store.feedback(name):
                if f["general"]:
                    fmap[f["id"]] = {"u": None, "general": True}
                    continue
                am = amap.get(f["anchor"])
                ui = am["u"] if am else None
                ent = {"u": ui}
                if ui is not None and f["span"]:
                    r = find_span(units[ui].plain, f["span"])
                    ent["so"] = r is not None
                    if r:
                        ent["sp"] = list(r)
                        ent["sr"] = list(units[ui].raw_range(*r))
                fmap[f["id"]] = ent
            return units, {"anchors": {a: v["u"] for a, v in amap.items()}, "suggestions": smap, "feedback": fmap,
                           "fuzzy": [a for a, v in amap.items() if v.get("how") == "fuzzy"]}

    def persist_cited(self, name: str, smap: dict):
        for sid, ent in smap.items():
            s = self.store.suggestion(int(sid))
            if not s or ent["u"] is None:
                continue
            if ent["st"] == "cited" and s["status"] != "cited":
                self.store.set_status(int(sid), "cited", export=False)
            elif ent["st"] == "open" and s["status"] == "cited":
                self.store.set_status(int(sid), "open", export=False)
        self.store.export()

    def find_unit(self, units: list[Unit], anchor: str | None, start: int | None) -> Unit | None:
        cands = [u for u in units if anchor and u.norm == anchor]
        if cands:
            if start is None:
                return cands[0]
            return min(cands, key=lambda u: abs(u.start - start))
        if start is not None:
            return unit_at(units, start)
        return None


def create_app(tex_root: Path, bib_path: Path, db: Path | None = None, live: bool = True, judge: bool = True,
               backups: Path | None = None) -> FastAPI:
    A = App(tex_root, bib_path, db, live=live, judge=judge, backups=backups)
    api = FastAPI(title="citeditor")
    api.add_middleware(GZipMiddleware, minimum_size=2000)
    api.state.A = A

    @api.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    api.mount("/static", StaticFiles(directory=STATIC), name="static")

    @api.get("/api/files")
    def files():
        return {"files": A.files(), "tex_root": str(A.tex_root), "bib": str(A.bib.path)}

    @api.get("/api/file")
    def get_file(name: str):
        p = A.path(name)
        t = p.read_text()
        return {"name": name, "text": t, "hash": sha(t)}

    @api.get("/api/filestat")
    def filestat(name: str):
        p = A.path(name)
        t = p.read_text()
        return {"name": name, "hash": sha(t)}

    @api.get("/api/state")
    def state():
        A.check_external()
        return {"version": A.store.version, "live": A.worker.status()}

    @api.post("/api/segment")
    def seg(body: dict = Body(...)):
        name, text = req(body, "name"), req(body, "text")
        A.path(name)
        A.check_external()
        try:
            on_disk = A.path(name).read_text() == text
        except OSError:
            on_disk = False
        units, m = A.compute(name, text, on_disk=on_disk)
        mapped = {units[e["u"]].norm for e in m["suggestions"].values() if e["u"] is not None}
        A.worker.observe(name, units, mapped)
        return {"units": [u.public() for u in units], **m, "version": A.store.version, "live": A.worker.status()}

    @api.get("/api/data")
    def data(name: str):
        A.path(name)
        keys = A.bib.keys()
        staged = A.bib.staged_keys()
        sugg = A.store.suggestions(name)
        pdfs = set()
        for s in sugg:
            if not s.get("placeholder") and (PDF_DIR / f"{s['key']}.pdf").exists():
                pdfs.add(s["key"])
        for s in sugg:
            s["in_bib"] = s["key"] in keys
            s["staged"] = s["key"] in staged
            s["has_pdf"] = s["key"] in pdfs and not s.get("placeholder")
            s.pop("history_json", None)
        return {"version": A.store.version, "suggestions": sugg, "notes": A.store.notes(name),
                "comments": A.store.comments(name), "sentence_notes": A.store.sentence_notes(name),
                "feedback": [fbmod.public(f) for f in A.store.feedback(name)], "bib_keys": sorted(keys)}

    @api.post("/api/cite")
    def do_cite(body: dict = Body(...)):
        name, text = req(body, "name"), req(body, "text")
        A.path(name)
        keys = [k for k in body.get("keys") or [] if k]
        if not keys:
            raise HTTPException(400, "no keys")
        units = segment(text)
        u = A.find_unit(units, body.get("anchor"), body.get("start"))
        mode = body.get("mode", "end")
        try:
            if mode == "cursor":
                edit = citemod.cite_at_cursor(text, u, keys, int(body.get("cursor", 0)))
            elif u is None:
                raise HTTPException(404, "sentence not found")
            elif mode == "span":
                edit = citemod.cite_after_span(text, u, keys, body.get("span") or "")
            else:
                edit = citemod.cite_at_end(text, u, keys)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        return {"edit": edit, "unit": u.idx if u else None}

    @api.post("/api/suggestions/{sid}/status")
    def set_status(sid: int, body: dict = Body(...)):
        try:
            A.store.set_status(sid, req(body, "status"))
        except KeyError as e:
            raise HTTPException(404, "no such suggestion") from e
        except AssertionError as e:
            raise HTTPException(400, "bad status") from e
        return {"ok": True, "version": A.store.version}

    @api.post("/api/suggestions/{sid}/reanchor")
    def reanchor(sid: int, body: dict = Body(...)):
        s = A.store.suggestion(sid)
        if not s:
            raise HTTPException(404, "no such suggestion")
        A.store.x("UPDATE suggestions SET anchor=?, anchor_line_hint=? WHERE id=?",
                  (req(body, "anchor"), body.get("line"), sid))
        A.store.bump()
        A.store.export()
        return {"ok": True}

    @api.post("/api/suggestions")
    def add_suggestion(body: dict = Body(...)):
        """Manual suggestion (from the search panel) attached to a sentence."""
        r = req(body, "result")
        ex = A.store.find_suggestion(req(body, "name"), req(body, "anchor"), body.get("span"), r["key"])
        if ex:
            # already a card (often a collapsed engine candidate): bring it back instead of adding a second one
            if ex["status"] in ("skipped", "rejected"):
                A.store.set_status(ex["id"], "open")
            return {"ok": True, "duplicate": True, "id": ex["id"], "source": ex["source"],
                    "status": A.store.suggestion(ex["id"])["status"]}
        sid = A.store.insert_suggestion(dict(
            chapter_file=req(body, "name"), anchor=req(body, "anchor"), anchor_line_hint=body.get("line"),
            span=body.get("span") or None, key=r["key"], title=r.get("title"), authors=r.get("authors"),
            year=r.get("year"), venue=r.get("venue"), doi=r.get("doi"), arxiv=r.get("arxiv"), in_pool=1,
            verdict="review" if r.get("is_review") else "manual", reasoning=f"Manual search: {body.get('query', '')}",
            quote=r.get("quote") or "", page=r.get("page"), quote_check="pool-text", source="manual",
            source_detail="manual search", orig_key=f"manual|{req(body, 'name')}|{req(body, 'anchor')[:200]}|{r['key']}"))
        return {"ok": True, "id": sid}

    @api.post("/api/notes")
    def add_note(body: dict = Body(...)):
        nid = A.store.add_note(req(body, "name"), req(body, "anchor"), req(body, "text"), body.get("suggestion_id"))
        return {"ok": True, "id": nid}

    @api.put("/api/notes/{nid}")
    def edit_note(nid: int, body: dict = Body(...)):
        A.store.update_note(nid, body.get("text", ""))
        return {"ok": True}

    @api.delete("/api/notes/{nid}")
    def del_note(nid: int):
        A.store.delete_note(nid)
        return {"ok": True}

    @api.get("/api/comments")
    def all_comments(name: str | None = None, only_open: bool = False):
        cs = A.store.comments(name, only_open)
        return {"comments": contexts(A.store, A.tex_root, cs)}

    @api.post("/api/comments")
    def add_comment(body: dict = Body(...)):
        cid = A.store.add_comment(req(body, "name"), req(body, "anchor"), req(body, "text"), body.get("line"), body.get("span"),
                                  body.get("suggestion_id"))
        return {"ok": True, "id": cid}

    # ------------------------------------------------------------------ supervisor feedback
    def fb_or_404(fid: int) -> dict:
        f = A.store.feedback_item(fid)
        if not f:
            raise HTTPException(404, "no such feedback item")
        return f

    @api.get("/api/feedback")
    def feedback_all(name: str | None = None):
        items = fbmod.locate(A.store, A.tex_root, A.store.feedback(name))
        out = [fbmod.public(f) for f in items]
        return {"items": out, "counts": fbmod.counts(out),
                "reviewers": sorted({f["reviewer"] for f in out}),
                "chapters": sorted({(f["chapter"] or 0, f["chapter_file"]) for f in out}),
                "categories": sorted({f["category"] or "" for f in out})}

    @api.post("/api/feedback/{fid}/status")
    def feedback_status(fid: int, body: dict = Body(...)):
        fb_or_404(fid)
        try:
            A.store.set_feedback_status(fid, req(body, "status"))
        except AssertionError as e:
            raise HTTPException(400, "bad status") from e
        return {"ok": True, "version": A.store.version, "item": fbmod.public(A.store.feedback_item(fid))}

    @api.put("/api/feedback/{fid}/response")
    def feedback_response(fid: int, body: dict = Body(...)):
        fb_or_404(fid)
        A.store.set_feedback_response(fid, str(body.get("text", "")))
        return {"ok": True, "version": A.store.version}

    @api.post("/api/feedback/{fid}/reanchor")
    def feedback_reanchor(fid: int, body: dict = Body(...)):
        fb_or_404(fid)
        A.store.reanchor_feedback(fid, req(body, "anchor"), body.get("line"))
        return {"ok": True}

    @api.post("/api/feedback/{fid}/ask")
    def feedback_ask(fid: int, body: dict = Body(default={})):
        """'Ask Claude': a comment linked to the item (the comments CLI and inbox show the feedback context)."""
        f = fb_or_404(fid)
        text = (body.get("text") or "").strip() or (
            f"Supervisor feedback {f['item_id']} ({f['reviewer']}): how could I address this?")
        cid = A.store.add_comment(f["chapter_file"], f["anchor"] or "", text, body.get("line") or f["line_hint"],
                                  f["span"], None, feedback_id=f["id"])
        return {"ok": True, "id": cid}

    @api.get("/api/feedback/{fid}/image")
    def feedback_image(fid: int):
        p = fbmod.image_path(fb_or_404(fid))
        if not p:
            raise HTTPException(404, "no image")
        return FileResponse(p)

    @api.get("/api/feedback/{fid}/pdf")
    def feedback_pdf(fid: int):
        p = fbmod.pdf_path(fb_or_404(fid))
        if not p:
            raise HTTPException(404, "no PDF")
        return FileResponse(p, media_type="application/pdf")

    @api.post("/api/feedback/export")
    def feedback_export():
        path, txt = fbmod.export_md(A.store, A.tex_root)
        return {"ok": True, "path": str(path), "text": txt}

    @api.post("/api/comments/{cid}/status")
    def comment_status(cid: int, body: dict = Body(...)):
        try:
            A.store.set_comment_status(cid, req(body, "status"))
        except (KeyError, AssertionError) as e:
            raise HTTPException(400, "bad comment/status") from e
        return {"ok": True}

    @api.delete("/api/comments/{cid}")
    def del_comment(cid: int):
        A.store.delete_comment(cid)
        return {"ok": True}

    @api.post("/api/save")
    def save(body: dict = Body(...)):
        name, text = req(body, "name"), req(body, "text")
        p = A.path(name)
        with A.save_lock:   # one save at a time: concurrent requests (double key handlers, retries) serialise
            disk = p.read_text()
            # identical content first: a repeated save of the same buffer is a no-op, never a false conflict
            if disk == text:
                return {"ok": True, "hash": sha(text), "unchanged": True}
            if sha(disk) != body.get("base_hash") and not body.get("force"):
                return JSONResponse(status_code=409, content={"error": "changed on disk", "disk_hash": sha(disk),
                                                              "disk_text": disk})
            A.backups.mkdir(parents=True, exist_ok=True)
            # with auto-save, keep at most one backup per file every BACKUP_EVERY seconds (the newest older version)
            prev = sorted(A.backups.glob(f"{p.stem}.*.tex"), key=lambda f: f.stat().st_mtime)
            backup = None
            if not prev or time.time() - prev[-1].stat().st_mtime >= BACKUP_EVERY or body.get("backup"):
                stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S-%f")[:-3]
                backup = A.backups / f"{p.stem}.{stamp}.tex"
                shutil.copy(p, backup)          # not copy2: the backup's mtime is the time it was taken
            fd, tmpname = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".citeditor.tmp", dir=p.parent)
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(tmpname, p.stat().st_mode & 0o777)
                os.replace(tmpname, p)
            except BaseException:
                Path(tmpname).unlink(missing_ok=True)
                raise
        units, m = A.compute(name, text, on_disk=True)
        A.persist_cited(name, m["suggestions"])
        return {"ok": True, "hash": sha(text), "backup": str(backup) if backup else None, "bib": A.add_missing_bib(text)}

    @api.post("/api/bib/sync")
    def bib_sync(body: dict = Body(...)):
        """The bib step of /api/save for an editor that saves the .tex itself (VS Code extension): persist cited
        statuses and append missing bib entries for `text`. Never writes the .tex file."""
        name, text = req(body, "name"), req(body, "text")
        p = A.path(name)
        try:
            on_disk = p.read_text() == text
        except OSError:
            on_disk = False
        units, m = A.compute(name, text, on_disk=on_disk)
        A.persist_cited(name, m["suggestions"])
        b = A.add_missing_bib(text)
        if b.get("added"):
            A.store.bump()
        return {"ok": True, "hash": sha(text), "on_disk": on_disk, "bib": b}

    @api.post("/api/bib/add-missing")
    def bib_add_missing(body: dict = Body(...)):
        """Append bib entries for the keys cited in `text` that no thesis bib file has (App.add_missing_bib) — without
        touching suggestion statuses or anchors (unlike /api/bib/sync, `text` may be a fragment such as
        '\\cite{Key}'; the VS Code "Add bib entry" quick fix). Never writes a .tex file."""
        text = req(body, "text")
        if not isinstance(text, str):
            raise HTTPException(400, "text must be a string")
        b = A.add_missing_bib(text)
        if b.get("added"):
            A.store.bump()
        return b

    @api.get("/api/search")
    def search(q: str = Query(..., min_length=2), k: int = 12):
        meta = A.meta.search(q, k=k)                     # key / author / year matches first
        res, mode = A.searcher.search(q, k=k, dense=A.searcher.index is not None)
        seen = {r["key"] for r in meta}
        res = meta + [r for r in res if r["key"] not in seen]
        if meta:
            mode = f"{len(meta)} key/author · text: {mode}"
        keys = A.bib.keys()
        for r in res:
            r["in_bib"] = r["key"] in keys
            r["has_pdf"] = (PDF_DIR / f"{r['key']}.pdf").exists()
        return {"results": res, "mode": mode}

    @api.post("/api/bib/paste/preview")
    def bib_paste_preview(body: dict = Body(...)):
        """Pasted BibTeX -> proposed keys, duplicates, cleaned entries (nothing is written)."""
        return {"items": A.bib.paste_preview(req(body, "text"))}

    @api.post("/api/bib/paste/add")
    def bib_paste_add(body: dict = Body(...)):
        """Append the chosen pasted entries ({key, entry, pool_key}) to the thesis references.bib (backup first)."""
        with A.bib_lock:
            res = A.bib.add_pasted(body.get("items") or [])
        if res["added"]:
            A.log("bib: pasted " + ", ".join(res["added"]))
            A.store.bump()
        return res

    @api.post("/api/live/selection")
    def live_selection(body: dict = Body(...)):
        """Live analysis of a marked part of a sentence: suggestions + JevK5 P(support) (see live.analyse_selection)."""
        sel = req(body, "selection")
        if len(sel.split()) < 2 and len(sel) < 6:
            raise HTTPException(400, "selection too short")
        with A.sel_lock:   # one analysis at a time (ollama serialises anyway); stale requests are dropped by the UI
            out = analyse_selection(A.searcher, A.meta, sel[:600], body.get("sentence", "")[:1500],
                                    k=int(body.get("k", 8)), use_judge=A.worker.use_judge and A.worker.enabled)
        keys = A.bib.keys()
        for r in out["results"]:
            r["in_bib"] = r["key"] in keys
            r["has_pdf"] = (PDF_DIR / f"{r['key']}.pdf").exists()
        return out

    @api.post("/api/import")
    def reimport():
        """Re-run the idempotent importer (e.g. after new idea files arrived); reads the tex from disk only."""
        from .importer import Importer
        with A.seg_lock:
            c = Importer(A.store, A.tex_root, log=A.log, feedback_dir=A.store.meta_get("feedback_dir")).run()
        A.store.bump()
        return {"inserted": sum(v for k, v in c.items() if k.endswith(":inserted")),
                "updated": sum(v for k, v in c.items() if k.endswith(":updated"))}

    @api.get("/api/live/status")
    def live_status():
        return A.worker.status()

    @api.get("/api/bib/{key}")
    def bib_entry(key: str, sid: int | None = None):
        if not KEY_RE.match(key):
            raise HTTPException(400, "bad key")
        fb = A.store.suggestion(sid) if sid else None
        e, origin = A.bib.entry(key, fb)
        return {"key": key, "in_bib": A.bib.has(key), "staged": key in A.bib.staged_keys(), "bibtex": e,
                "origin": origin}

    @api.post("/api/bib/keys")
    def bib_keys_info(body: dict = Body(...)):
        """Read-only key facts for the VS Code hover/diagnostics: {keys: [..]} -> {keys: {key: info}} (App.key_info)."""
        keys = req(body, "keys")
        if not isinstance(keys, list):
            raise HTTPException(400, "keys must be a list")
        return {"keys": A.key_info([str(k) for k in keys])}

    @api.post("/api/bib/stage")
    def bib_stage(body: dict = Body(...)):
        key = req(body, "key")
        if not KEY_RE.match(key):
            raise HTTPException(400, "bad key")
        fb = A.store.suggestion(req(body, "sid")) if body.get("sid") else None
        try:
            return {"result": A.bib.stage(key, fb)}
        except KeyError as e:
            raise HTTPException(404, "no BibTeX available") from e

    @api.post("/api/bib/append")
    def bib_append(body: dict = Body(...)):
        key = req(body, "key")
        if not KEY_RE.match(key):
            raise HTTPException(400, "bad key")
        if body.get("confirm") is not True:
            raise HTTPException(400, "confirmation required")
        fb = A.store.suggestion(req(body, "sid")) if body.get("sid") else None
        try:
            res = A.bib.append_to_thesis(key, fb)
        except KeyError as e:
            raise HTTPException(404, "no BibTeX available") from e
        A.store.bump()
        return {"result": res}

    @api.get("/pdf/{key}.pdf")
    def pdf(key: str):
        if not KEY_RE.match(key):
            raise HTTPException(400, "bad key")
        p = PDF_DIR / f"{key}.pdf"
        if not p.exists():
            raise HTTPException(404, "no PDF")
        return FileResponse(p, media_type="application/pdf")

    return api
