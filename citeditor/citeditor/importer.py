"""Import suggestions into data/citeditor.sqlite (idempotent; user status, notes and comments are kept).

  uv run python -m citeditor.importer [--tex-root DIR] [--db PATH] [--ideas-dir DIR] [--restore]

Sources: <refengine out>/ch{N}_citations.csv for every configured chapter N (authoritative reviewed set, source=review), the review JSONs
(statement notes), the engine shortlists (source=engine, candidates the review did not keep) and the
reference-idea files data/ideas/ch{N}.json (source=ideas), and supervisor feedback data/feedback/*.json (see
feedback.py). If the sqlite was just created and data/user_state.json
exists, the user state is restored from it.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from .anchor import resolve
from .bib import pool_con
from .segment import find_span, norm, segment
from .store import BIB_FILE, CFG, CHAPTERS_DIR, DATA, REF_OUT, Store, now

OUT = REF_OUT


def chapters() -> dict[int, str]:
    """Chapter number -> .tex file name, from the [chapters] table of the citetools config."""
    return {n: c.file for n, c in CFG.chapters.items()}


def _review_tags() -> dict[int, list[tuple[str, str]]]:
    """Review tags in priority order per chapter (current first) and the shortlist file each tag was reviewed from.
    Config citeditor.review_tags, e.g. "3" = [["full", "ch3.json"], ["final", "ch3_final.json"]]; default chNfinal."""
    conf = {int(k): [tuple(x) for x in v] for k, v in (CFG.get("citeditor.review_tags") or {}).items()}
    return {n: conf.get(n, [(f"ch{n}final", f"ch{n}.json")]) for n in chapters()}


REVIEW_TAGS = _review_tags()
ENGINE_SHORTLIST = {n: f"ch{n}.json" for n in (CFG.get("citeditor.engine_chapters") or chapters())}
ENGINE_TOP = 8


def okey(*parts) -> str:
    return hashlib.sha1("|".join("" if p is None else str(p) for p in parts).encode()).hexdigest()[:20]


def display_authors(a) -> str:
    if isinstance(a, str):
        try:
            a = json.loads(a)
        except ValueError:
            return a
    a = [x for x in (a or []) if x]
    if not a:
        return ""
    if len(a) <= 3:
        return ", ".join(a)
    return f"{a[0]} et al."


def _int(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def _float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


class Importer:
    def __init__(self, store: Store, tex_root: Path, ideas_dir: Path | None = None, log=print,
                 feedback_dir: Path | None = None):
        self.s = store
        self.tex_root = Path(tex_root)
        self.ideas_dir = Path(ideas_dir or DATA / "ideas")
        self.feedback_dir = Path(feedback_dir or DATA / "feedback")
        self.pool = pool_con()
        self.log = log
        self.counts: Counter = Counter()
        self._units: dict[str, list] = {}
        self._pool_keys: set[str] | None = None
        self._bib_keys: set[str] | None = None
        self._placeholders: dict[str, str] = {}     # placeholder key -> identity (doi or title)
        self._produced: set[str] = set()             # orig_keys produced by the current source pass

    # ------------------------------------------------------------------ helpers
    def units(self, fname: str):
        if fname not in self._units:
            p = self.tex_root / fname
            self._units[fname] = segment(p.read_text()) if p.exists() else []
        return self._units[fname]

    def norms(self, fname: str) -> set[str]:
        return {u.norm for u in self.units(fname)}

    def match(self, fname: str, items: list[tuple[str, float | None]]) -> dict:
        """{(norm, hint): (anchor, line)}: anchor = current unit's norm (or the text itself if unmatched)."""
        res = resolve(items, self.units(fname), allow_contain=True, threshold=0.7)
        out = {}
        for k, m in res.items():
            out[k] = (m.unit.norm, m.unit.line) if m.unit else (k[0], k[1])
        return out

    def paper(self, key: str) -> dict | None:
        if not self.pool or not key:
            return None
        r = self.pool.execute("SELECT key, title, authors, year, venue, doi, arxiv FROM papers WHERE key=?",
                              (key,)).fetchone()
        return dict(r) if r else None

    def pool_keys(self) -> set[str]:
        if self._pool_keys is None:
            self._pool_keys = {r[0] for r in self.pool.execute("SELECT key FROM papers")} if self.pool else set()
        return self._pool_keys

    def bib_keys(self) -> set[str]:
        if self._bib_keys is None:
            from .bib import split_entries
            self._bib_keys = set()
            for p in (self.tex_root.parent / CFG.get("paths.bib"), BIB_FILE):
                if p.exists():
                    self._bib_keys |= set(split_entries(p.read_text(errors="replace")))
        return self._bib_keys

    def pool_key_for(self, ref: dict) -> str | None:
        """Pool key of a keyless idea ref, found by DOI or arXiv id."""
        if not self.pool:
            return None
        doi = (ref.get("doi") or "").strip().lower()
        doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)
        if doi:
            r = self.pool.execute("SELECT key FROM papers WHERE lower(doi)=?", (doi,)).fetchone()
            if r:
                return r[0]
        ax = re.sub(r"v\d+$", "", (ref.get("arxiv") or "").strip())
        if ax:
            r = self.pool.execute("SELECT key FROM papers WHERE arxiv=? OR arxiv LIKE ?", (ax, ax + "v%")).fetchone()
            if r:
                return r[0]
        return None

    def placeholder_for(self, ref: dict) -> str:
        """FirstauthorYYYY, with a letter suffix when that key belongs to another paper (pool, bib, placeholder)."""
        base = placeholder_key(ref)
        ident = (ref.get("doi") or "").strip().lower() or norm(ref.get("title") or "")
        taken = self.pool_keys() | self.bib_keys()
        for suf in [""] + [chr(c) for c in range(ord("a"), ord("z") + 1)] + [f"x{n}" for n in range(1, 100)]:
            k = base + suf
            if k in taken:
                continue
            if self._placeholders.get(k, ident) == ident:
                self._placeholders[k] = ident
                return k
        return base + "x"

    def upsert(self, rec: dict, same_source_ok: bool = False) -> str:
        """Insert or refresh (content fields only) by orig_key; cross-source dedup on (file, anchor, span, key).

        A row whose stored anchor is no longer a sentence of the file on disk takes the importer's fresh anchor."""
        ex = self.s.q("SELECT id, anchor, history_json FROM suggestions WHERE orig_key=?", (rec["orig_key"],))
        content = ["title", "authors", "year", "venue", "doi", "arxiv", "in_pool", "verdict", "qual", "confidence",
                   "reasoning", "quote", "page", "quote_check", "source_detail", "rec", "role", "placeholder", "rank"]
        self._produced.add(rec["orig_key"])
        if ex:
            self.s.x(f"UPDATE suggestions SET {', '.join(c + '=?' for c in content)} WHERE id=?",
                     [rec.get(c) for c in content] + [ex[0]["id"]])
            norms = self.norms(rec["chapter_file"])
            if ex[0]["anchor"] != rec["anchor"] and ex[0]["anchor"] not in norms and rec["anchor"] in norms:
                hist = json.loads(ex[0]["history_json"] or "[]")
                hist.append({"t": now(), "anchor_from": ex[0]["anchor"], "how": "import"})
                self.s.x("UPDATE suggestions SET anchor=?, anchor_line_hint=?, history_json=? WHERE id=?",
                         (rec["anchor"], rec.get("anchor_line_hint"), json.dumps(hist), ex[0]["id"]))
                self.counts[f"{rec['chapter_file']}:reanchored"] += 1
            return "updated"
        other = self.s.find_suggestion(rec["chapter_file"], rec["anchor"], rec.get("span"), rec["key"])
        if other and same_source_ok and other["source"] == rec["source"]:
            other = None     # a second CSV row for the same statement and key (e.g. a 'qualifies' caveat)
        if other:
            if other["source"] != rec["source"] and rec["source"] != "engine":
                det = other["source_detail"] or ""
                tag = f"also: {rec['source']}"
                if tag not in det:
                    self.s.x("UPDATE suggestions SET source_detail=? WHERE id=?",
                             ((det + "; " if det else "") + tag, other["id"]))
            return "duplicate"
        self.s.insert_suggestion(rec, export=False)
        return "inserted"

    def sentence_note(self, fname, anchor, line, source, needs, note, stmt):
        """Keyed by the statement text (stable), not by the current anchor (which follows edits).

        Rows from older imports (keyed by the anchor at that time) are adopted: same anchor and source, or else the
        same note text and source."""
        k = "n2:" + okey("note", fname, stmt, source)
        row = self.s.q("SELECT id, anchor FROM sentence_notes WHERE orig_key=?", (k,))
        if not row:
            row = self.s.q("SELECT id, anchor FROM sentence_notes WHERE chapter_file=? AND anchor=? AND source=? AND "
                           "orig_key NOT LIKE 'n2:%' ORDER BY id", (fname, anchor, source))
        if not row:
            row = self.s.q("SELECT id, anchor FROM sentence_notes WHERE chapter_file=? AND source=? AND note=? AND "
                           "orig_key NOT LIKE 'n2:%' ORDER BY id", (fname, source, note))
        if row:
            r = row[0]
            norms = self.norms(fname)
            new_anchor = anchor if (r["anchor"] not in norms and anchor in norms) else r["anchor"]
            self.s.x("UPDATE sentence_notes SET needs_citation=?, note=?, orig_key=?, anchor=? WHERE id=?",
                     (needs, note, k, new_anchor, r["id"]))
            # duplicates left by earlier imports (same sentence, source and text)
            self.s.x("DELETE FROM sentence_notes WHERE chapter_file=? AND anchor=? AND source=? AND note=? AND id<>? "
                     "AND orig_key NOT LIKE 'n2:%'", (fname, new_anchor, source, note, r["id"]))
            return
        self.s.x("INSERT INTO sentence_notes (chapter_file, anchor, line_hint, source, needs_citation, note, orig_key) "
                 "VALUES (?,?,?,?,?,?,?)", (fname, anchor, line, source, needs, note, k))
        self.counts[f"{fname}:sentence_notes"] += 1

    # ------------------------------------------------------------------ 1. reviewed suggestions
    def import_review(self, n: int, fname: str):
        path = OUT / f"ch{n}_citations.csv"
        if not path.exists():
            return
        rows = list(csv.DictReader(path.open()))
        stm = {}
        for r in rows:
            stm.setdefault(norm(r["statement"]), _float(r.get("line_now")) or _float(r.get("line")))
        amap = self.match(fname, list(stm.items()))
        reviewed: dict[str, set] = defaultdict(set)
        noted: set = set()
        # statement notes from the review JSONs (current tag first)
        for tag, sl_name in REVIEW_TAGS.get(n, []):
            sl_path = OUT / "shortlist" / sl_name
            if not sl_path.exists():
                continue
            text_of = {float(s["line"]): s["text"] for s in json.loads(sl_path.read_text())}
            pairs = []
            for f in sorted((OUT / "review").glob(f"{tag}_g*.json")):
                for st in json.loads(f.read_text()).get("statements", []):
                    t = text_of.get(float(st["line"]))
                    if t:
                        pairs.append((t, st))
            nm = self.match(fname, [(norm(t), _float(st["line"])) for t, st in pairs])
            for t, st in pairs:
                anchor, line = nm[(norm(t), _float(st["line"]))]
                if anchor in noted:
                    continue
                note = st.get("note") or ""
                if st.get("change_note"):
                    note += f" (follow-up: {st['change_note']})"
                self.sentence_note(fname, anchor, line, f"review:{tag}", 1 if st.get("needs_citation") else 0, note,
                                   norm(t))
                noted.add(anchor)
        seen: Counter = Counter()
        for r in rows:
            k0 = norm(r["statement"])
            anchor, line = amap[(k0, stm[k0])]
            key = (r.get("key") or "").strip()
            if not key:
                if anchor not in noted:
                    self.sentence_note(fname, anchor, line, "review", 0, r.get("comment") or "no citation", k0)
                    noted.add(anchor)
                continue
            reviewed[k0].add(key)
            occ = seen[(k0, key)]          # several rows per (statement, key): e.g. 'supports' + 'qualifies' caveat
            seen[(k0, key)] += 1
            p = self.paper(key) or {}
            det = [f"ch{n}_citations.csv"]
            if r.get("challenged"):
                det.append(f"challenged: {r['challenged']}")
            if r.get("flags"):
                det.append(r["flags"])
            if r.get("version"):
                det.append(r["version"])
            rec = dict(chapter_file=fname, anchor=anchor, anchor_line_hint=line, span=None, key=key,
                       title=p.get("title"), authors=display_authors(p.get("authors")), year=p.get("year"),
                       venue=p.get("venue"), doi=p.get("doi"), arxiv=p.get("arxiv"), in_pool=1 if p else 0,
                       verdict=r.get("verdict") or None, qual=r.get("qual") or None,
                       confidence=r.get("confidence") or None, reasoning=r.get("comment") or "",
                       quote=r.get("quote") or "", page=_int(r.get("page")), quote_check=r.get("check") or None,
                       source="review", source_detail="; ".join(det), rec=1 if r.get("rec") == "True" else 0,
                       orig_key=okey("review", fname, k0, "", key) if occ == 0 else
                       okey("review", fname, k0, "", key, occ))
            self.counts[f"{fname}:review:{self.upsert(rec, same_source_ok=True)}"] += 1
        self._reviewed = reviewed

    # ------------------------------------------------------------------ 2. engine shortlists
    def import_engine(self, n: int, fname: str):
        path = OUT / "shortlist" / ENGINE_SHORTLIST.get(n, "")
        if n not in ENGINE_SHORTLIST or not path.exists():
            return
        sl = json.loads(path.read_text())
        amap = self.match(fname, [(norm(s["text"]), _float(s["line"])) for s in sl])
        reviewed = getattr(self, "_reviewed", {})
        for s in sl:
            k0 = norm(s["text"])
            anchor, line = amap[(k0, _float(s["line"]))]
            have = reviewed.get(k0, set()) | set(s.get("existing_cites") or [])
            rank = 0
            for c in s.get("candidates", []):
                if c["key"] in have:
                    continue
                rank += 1
                if rank > ENGINE_TOP:
                    break
                ps = c.get("passages") or []
                best = max(ps, key=lambda x: (x.get("p_support") or 0)) if ps else {}
                p = self.paper(c["key"]) or {}
                sup, con, rev = c.get("p_support"), c.get("p_contradict"), c.get("p_review_fit")
                bits = [f"Engine candidate #{rank} (not kept by the review)."]
                if sup is not None:
                    bits.append(f"Judge P(support) = {sup:.2f}")
                if con is not None:
                    bits.append(f"P(contradict) = {con:.2f}")
                if rev is not None:
                    bits.append(f"P(review fit) = {rev:.2f}")
                if c.get("paper_kind"):
                    bits.append(f"kind: {c['paper_kind'].replace('_', ' ')}")
                conf = None if sup is None else ("high" if sup >= 0.8 else "medium" if sup >= 0.6 else "low")
                rec = dict(chapter_file=fname, anchor=anchor, anchor_line_hint=line, span=None, key=c["key"],
                           title=c.get("title") or p.get("title"), authors=display_authors(p.get("authors")),
                           year=c.get("year") or p.get("year"), venue=c.get("venue") or p.get("venue"),
                           doi=c.get("doi") or p.get("doi"), arxiv=c.get("arxiv") or p.get("arxiv"),
                           in_pool=1 if p else 0, verdict="review" if c.get("is_review") else "engine", qual=None,
                           confidence=conf, reasoning=(bits[0] + " " + ", ".join(bits[1:])).strip(),
                           quote=best.get("quote") or best.get("text") or "", page=_int(best.get("page")),
                           quote_check="pool-text" if best else None, source="engine",
                           source_detail=f"shortlist/{path.name}", rank=rank,
                           orig_key=okey("engine", fname, k0, "", c["key"]))
                self.counts[f"{fname}:engine:{self.upsert(rec)}"] += 1

    # ------------------------------------------------------------------ 3. reference ideas
    @staticmethod
    def load_ideas(path: Path) -> dict | None:
        """Tolerates a partially written file: salvages the complete items."""
        if not path.exists():
            return None
        txt = path.read_text(errors="replace")
        try:
            d = json.loads(txt)
            return d if isinstance(d, dict) else {"items": d}
        except ValueError:
            pass
        out = {"items": [], "partial": True}
        m = re.search(r'"items"\s*:\s*\[', txt)
        if not m:
            return out
        dec = json.JSONDecoder()
        i = m.end()
        while True:
            while i < len(txt) and txt[i] in " \t\r\n,":
                i += 1
            if i >= len(txt) or txt[i] == "]":
                break
            try:
                obj, j = dec.raw_decode(txt, i)
            except ValueError:
                break
            out["items"].append(obj)
            i = j
        return out

    def import_ideas(self, n: int, fname: str):
        d = self.load_ideas(self.ideas_dir / f"ch{n}.json")
        if not d:
            return
        if d.get("partial"):
            self.log(f"  ideas ch{n}: partial file, {len(d['items'])} complete items salvaged")
        items = [it for it in d.get("items", []) if isinstance(it, dict) and it.get("sentence_tex")]
        keyed = []
        for it in items:
            plain = " ".join(u.plain for u in segment(it["sentence_tex"])) or it["sentence_tex"]
            keyed.append((norm(plain), _float(it.get("line_hint"))))
        amap = self.match(fname, keyed)
        units_by_norm = {u.norm: u for u in self.units(fname)}
        self._produced = set()
        for it, k in zip(items, keyed):
            anchor, line = amap[k]
            span = it.get("span") or None
            u = units_by_norm.get(anchor)
            if span and u is not None and find_span(u.plain, span) is None:
                self.counts[f"{fname}:ideas:span_not_found"] += 1
            for ref in it.get("refs") or []:
                if not isinstance(ref, dict):
                    continue
                key = (ref.get("key") or "").strip()
                placeholder = 0
                if not key:
                    key = self.pool_key_for(ref)
                if not key:
                    key = self.placeholder_for(ref)
                    placeholder = 1
                p = self.paper(key) if not placeholder else None
                det = ["ideas"]
                if ref.get("source"):
                    det.append(ref["source"])
                if placeholder:
                    det.append("not in pool/bib")
                rec = dict(chapter_file=fname, anchor=anchor, anchor_line_hint=line, span=span, key=key,
                           title=ref.get("title") or (p or {}).get("title"),
                           authors=ref.get("authors") or display_authors((p or {}).get("authors")),
                           year=_int(ref.get("year")) or (p or {}).get("year"), venue=ref.get("venue") or
                           (p or {}).get("venue"), doi=ref.get("doi") or (p or {}).get("doi"),
                           arxiv=ref.get("arxiv") or (p or {}).get("arxiv"),
                           in_pool=1 if (p or ref.get("in_pool")) and not placeholder else 0,
                           verdict=ref.get("verdict") or None, qual=None, confidence=ref.get("confidence") or None,
                           reasoning=ref.get("reasoning") or "", quote=ref.get("quote") or "",
                           page=_int(ref.get("page")), quote_check=ref.get("quote_check") or None, source="ideas",
                           source_detail="; ".join(det), role=it.get("role"), placeholder=placeholder,
                           orig_key=okey("ideas", fname, k[0], span or "", key))
                self.counts[f"{fname}:ideas:{self.upsert(rec)}"] += 1
        if not d.get("partial"):
            self.drop_stale(fname, "ideas")

    def drop_stale(self, fname: str, source: str):
        """Remove imported rows the source no longer produces (e.g. a placeholder key that changed), unless the user
        touched them (status, notes, comments)."""
        rows = self.s.q("SELECT id, orig_key FROM suggestions WHERE chapter_file=? AND source=? AND status='open' AND "
                        "id NOT IN (SELECT suggestion_id FROM notes WHERE suggestion_id IS NOT NULL) AND "
                        "id NOT IN (SELECT suggestion_id FROM comments WHERE suggestion_id IS NOT NULL)",
                        (fname, source))
        stale = [r["id"] for r in rows if r["orig_key"] not in self._produced]
        for sid in stale:
            self.s.x("DELETE FROM suggestions WHERE id=?", (sid,))
        if stale:
            self.counts[f"{fname}:{source}:removed_stale"] += len(stale)

    # ------------------------------------------------------------------ run
    def run(self, only: list[int] | None = None, restore: bool | None = None) -> Counter:
        fresh = self.s.fresh
        self.s._export_enabled = False
        try:
            for n, fname in sorted(chapters().items()):
                if only and n not in only:
                    continue
                if not (self.tex_root / fname).exists():
                    self.log(f"  ch{n}: {fname} not found in {self.tex_root}, skipped")
                    continue
                self._reviewed = {}
                self._produced = set()
                self.import_review(n, fname)
                self.import_engine(n, fname)
                self.import_ideas(n, fname)
            from .feedback import import_feedback
            import_feedback(self, self.feedback_dir)
        finally:
            self.s._export_enabled = True
        if restore or (restore is None and fresh):
            r = self.s.restore()
            self.counts["restored_suggestions"] += r["suggestions"]
            self.counts["restored_notes"] += r["notes"]
            self.counts["restored_comments"] += r["comments"]
            self.counts["restored_feedback"] += r["feedback"]
        self.s.fresh = False
        self.s.meta_set("tex_root", str(self.tex_root))
        self.s.meta_set("feedback_dir", str(self.feedback_dir))
        self.s.bump()
        self.s.export()
        return self.counts


def placeholder_key(ref: dict) -> str:
    a = (ref.get("authors") or "").split(",")[0].split(" and ")[0].replace("et al.", "").strip()
    sur = a.split()[-1] if a.split() else "Anon"
    sur = unicodedata.normalize("NFKD", sur).encode("ascii", "ignore").decode()
    sur = re.sub(r"[^A-Za-z]", "", sur).capitalize() or "Anon"
    return f"{sur}{ref.get('year') or ''}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tex-root", default=str(CHAPTERS_DIR))
    ap.add_argument("--db", default=str(DATA / "citeditor.sqlite"))
    ap.add_argument("--ideas-dir", default=str(DATA / "ideas"))
    ap.add_argument("--feedback-dir", default=str(DATA / "feedback"))
    ap.add_argument("--chapter", type=int, action="append")
    ap.add_argument("--restore", action="store_true", help="apply data/user_state.json even if the db exists")
    a = ap.parse_args(argv)
    store = Store(a.db)
    imp = Importer(store, Path(a.tex_root), Path(a.ideas_dir), feedback_dir=Path(a.feedback_dir))
    c = imp.run(a.chapter, restore=True if a.restore else None)
    for k in sorted(c):
        print(f"{k:40s} {c[k]}")
    tot = store.q("SELECT chapter_file, source, count(*) n FROM suggestions GROUP BY 1,2 ORDER BY 1,2")
    print("\nsuggestions in db:")
    for r in tot:
        print(f"  {r['chapter_file']:22s} {r['source']:8s} {r['n']}")
    fb = store.q("SELECT reviewer, chapter_file, count(*) n, sum(general) g FROM feedback GROUP BY 1,2 ORDER BY 2,1")
    if fb:
        print("\nfeedback in db:")
        for r in fb:
            print(f"  {r['chapter_file']:22s} {r['reviewer']:10s} {r['n']} ({r['g']} chapter-level)")


if __name__ == "__main__":
    main()
