"""Supervisor feedback: import of data/feedback/*.json, location in the current tex, status export, CLI.

  uv run python -m citeditor.feedback list [--status open] [--reviewer NAME] [--json]
  uv run python -m citeditor.feedback show <id|fid|item id>
  uv run python -m citeditor.feedback status <ref> open|addressed|wont_fix|discuss
  uv run python -m citeditor.feedback respond <ref> "text"
  uv run python -m citeditor.feedback export [--out data/feedback_status.md]

A feedback file (one per reviewer and chapter, any number) looks like
  {"reviewer": "...", "chapter": 3, "file": "03.tex", "source_pdf": "feedback/x.pdf",
   "items": [{"id": "T3-001", "page": 19, "comment": "verbatim", "sentence_tex": "excerpt or null",
              "line_hint": 1, "span": "substring of the sentence's plain text or null", "match": "exact|...|general",
              "category": "...", "summary": "...", "addressed_guess": "no|partly|yes", "addressed_reason": "...",
              "image": "img/T3-001.png", "marked_text": ..., "pdf_context": ..., "annot_types": [...], "thread": [...]}]}
Items without `sentence_tex` are chapter-level ("general"). Items with one are anchored to the current sentence by
normalised text (containment, then fuzzy) and then follow edits like suggestions. The user's status, response and
history live in the db and in user_state.json; a re-import only refreshes the reviewer's content.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import unicodedata
from pathlib import Path

from .anchor import resolve
from .segment import find_span, norm, segment
from .store import CFG, CHAPTERS_DIR, DATA, FEEDBACK_STATUS, REPO, Store, now

FEEDBACK_DIR = DATA / "feedback"
STATUS_LABEL = {"open": "open", "addressed": "addressed", "wont_fix": "won't fix", "discuss": "to discuss"}
CONTENT = ["source_file", "source_path", "source_pdf", "reviewer", "chapter", "chapter_file", "item_id", "page",
           "annot_types", "comment", "marked_text", "pdf_context", "sentence_tex", "span", "match", "category",
           "summary", "addressed_guess", "addressed_reason", "image", "thread_json", "ord"]


def load_file(path: Path) -> dict | None:
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    if isinstance(d, list):
        d = {"items": d}
    if not isinstance(d, dict) or not isinstance(d.get("items"), list):
        return None
    return d


def excerpt_norm(tex: str) -> str:
    """Normalised plain text of a raw tex excerpt, cleaned exactly like the segmenter cleans sentences."""
    plain = " ".join(u.plain for u in segment(tex)) or tex
    return norm(plain)


def import_feedback(imp, feedback_dir: Path) -> None:
    """Called by Importer.run(); `imp` is the Importer (store, tex_root, units(), norms(), counts, log)."""
    from .importer import chapters
    s = imp.s
    feedback_dir = Path(feedback_dir)
    if not feedback_dir.is_dir():
        return
    chs = chapters()
    present = sorted(feedback_dir.glob("*.json"))
    for path in present:
        d = load_file(path)
        if d is None:
            imp.log(f"  feedback {path.name}: unreadable, skipped")
            continue
        produced: set[str] = set()
        by_file: dict[str, list] = {}
        for k, it in enumerate(d["items"]):
            if not isinstance(it, dict) or not it.get("id"):
                continue
            fname = it.get("file") or d.get("file") or chs.get(int(d.get("chapter") or 0))
            if not fname or not (imp.tex_root / fname).exists():
                imp.counts[f"feedback:{path.name}:no_file"] += 1
                continue
            by_file.setdefault(fname, []).append((k, it))
        for fname, items in by_file.items():
            units = imp.units(fname)
            norms = imp.norms(fname)
            keyed = {}
            for k, it in items:
                st = (it.get("sentence_tex") or "").strip()
                if st:
                    keyed[k] = (excerpt_norm(st), _f(it.get("line_hint")))
            res = resolve(list(keyed.values()), units, allow_contain=True, threshold=0.7)
            # fallback: the marked text (highlight / underline) when the excerpt no longer matches
            for k, it in items:
                if k in keyed and res[keyed[k]].unit is None and it.get("marked_text"):
                    alt = (excerpt_norm(it["marked_text"]), keyed[k][1])
                    m = resolve([alt], units, allow_contain=True, threshold=0.7)[alt]
                    if m.unit is not None:
                        res[keyed[k]] = m
            for k, it in items:
                fid = f"{path.stem}:{it['id']}"
                produced.add(fid)
                general = 0 if k in keyed else 1
                if general:
                    anchor, line = "", _f(it.get("line_hint"))
                else:
                    m = res[keyed[k]]
                    anchor, line = (m.unit.norm, m.unit.line) if m.unit else keyed[k]
                    if m.unit is None:
                        imp.counts[f"{fname}:feedback:unmatched"] += 1
                    elif it.get("span") and find_span(m.unit.plain, it["span"]) is None:
                        imp.counts[f"{fname}:feedback:span_not_found"] += 1
                rec = dict(source_file=path.name, source_path=str(path.resolve()), source_pdf=d.get("source_pdf"),
                           reviewer=it.get("reviewer") or d.get("reviewer") or path.stem, chapter=d.get("chapter"),
                           chapter_file=fname, item_id=str(it["id"]), page=_i(it.get("page")),
                           annot_types=json.dumps(it.get("annot_types") or []), comment=it.get("comment") or "",
                           marked_text=it.get("marked_text"), pdf_context=it.get("pdf_context"),
                           sentence_tex=it.get("sentence_tex"), span=it.get("span") or None, match=it.get("match"),
                           category=it.get("category"), summary=it.get("summary"),
                           addressed_guess=it.get("addressed_guess"), addressed_reason=it.get("addressed_reason"),
                           image=it.get("image"), thread_json=json.dumps(it.get("thread") or [], ensure_ascii=False),
                           ord=k)
                ex = s.q("SELECT id, anchor, general, history_json FROM feedback WHERE fid=?", (fid,))
                if ex:
                    e = ex[0]
                    s.x(f"UPDATE feedback SET {', '.join(c + '=?' for c in CONTENT)} WHERE id=?",
                        [rec[c] for c in CONTENT] + [e["id"]])
                    # take the fresh anchor only when the stored one is not a sentence of the file on disk
                    if general != e["general"] or (not general and e["anchor"] != anchor and
                                                   e["anchor"] not in norms and anchor in norms):
                        hist = json.loads(e["history_json"] or "[]")
                        hist.append({"t": now(), "anchor_from": e["anchor"], "how": "import"})
                        s.x("UPDATE feedback SET anchor=?, line_hint=?, general=?, history_json=? WHERE id=?",
                            (anchor, line, general, json.dumps(hist), e["id"]))
                        s.x("UPDATE comments SET anchor=? WHERE feedback_id=?", (anchor, e["id"]))
                        imp.counts[f"{fname}:feedback:reanchored"] += 1
                    imp.counts[f"{fname}:feedback:updated"] += 1
                else:
                    t = now()
                    cols = CONTENT + ["fid", "anchor", "line_hint", "general", "status", "response", "history_json",
                                      "created", "updated"]
                    vals = [rec[c] for c in CONTENT] + [fid, anchor, line, general, "open", "", "[]", t, t]
                    s.x(f"INSERT INTO feedback ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)
                    imp.counts[f"{fname}:feedback:inserted"] += 1
        # items the file no longer has: drop them unless the user touched them
        for r in s.q("SELECT id, fid FROM feedback WHERE source_file=? AND status='open' AND IFNULL(response,'')='' "
                     "AND id NOT IN (SELECT feedback_id FROM comments WHERE feedback_id IS NOT NULL)", (path.name,)):
            if r["fid"] not in produced:
                s.x("DELETE FROM feedback WHERE id=?", (r["id"],))
                imp.counts[f"feedback:{path.name}:removed_stale"] += 1
    # files that are gone altogether (an unreadable file still counts as present): drop their untouched items too
    names = {p.name for p in present}
    for r in s.q("SELECT id, source_file FROM feedback WHERE status='open' AND IFNULL(response,'')='' "
                 "AND id NOT IN (SELECT feedback_id FROM comments WHERE feedback_id IS NOT NULL)"):
        if r["source_file"] not in names:
            s.x("DELETE FROM feedback WHERE id=?", (r["id"],))
            imp.counts[f"feedback:{r['source_file']}:removed_stale"] += 1


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _i(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------- location against the file on disk
def locate(store: Store, tex_root: Path, items: list[dict]) -> list[dict]:
    """Attach current_line, section, sentence (plain), orphaned, n_comments to each item (resolved on disk text)."""
    by_file: dict[str, list[dict]] = {}
    for f in items:
        by_file.setdefault(f["chapter_file"], []).append(f)
    ncom: dict[int, dict] = {}
    for c in store.comments():
        if c.get("feedback_id"):
            e = ncom.setdefault(c["feedback_id"], {"n": 0, "open": 0, "answered": 0})
            e["n"] += 1
            if c["status"] in e:
                e[c["status"]] += 1
    out = []
    for fname, fs in by_file.items():
        p = Path(tex_root) / fname
        text = p.read_text() if p.exists() else ""
        units = segment(text)
        keys = [(f["anchor"], f["line_hint"]) for f in fs if not f["general"]]
        res = resolve(keys, units) if keys else {}
        first_section = units[0].section if units else ""
        for f in fs:
            d = dict(f)
            d["comments"] = ncom.get(f["id"], {"n": 0, "open": 0, "answered": 0})
            if f["general"]:
                d.update(current_line=None, section=first_section, sentence=None, orphaned=False, unit_start=-1)
            else:
                u = res[(f["anchor"], f["line_hint"])].unit
                d.update(current_line=u.line if u else None, section=u.section if u else None,
                         sentence=u.plain if u else None, orphaned=u is None, unit_start=u.start if u else None)
            out.append(d)
    return out


def public(f: dict) -> dict:
    d = dict(f)
    for k in ("annot_types", "thread_json", "history_json"):
        try:
            d[k.replace("_json", "")] = json.loads(d.pop(k) or "[]")
        except (TypeError, ValueError):
            d[k.replace("_json", "")] = []
    d.pop("source_path", None)
    d["has_image"] = bool(image_path(f))
    d["has_pdf"] = bool(pdf_path(f))
    return d


def image_path(f: dict) -> Path | None:
    if not f.get("image") or not f.get("source_path"):
        return None
    base = Path(f["source_path"]).parent.resolve()
    p = (base / f["image"]).resolve()
    if base not in p.parents or p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif") or not p.exists():
        return None
    return p


def pdf_path(f: dict) -> Path | None:
    """The reviewer's annotated PDF: `source_pdf` absolute, or relative to paths.feedback_pdf_bases (config), the config
    file's directory, the repository or the feedback dir."""
    sp = f.get("source_pdf")
    if not sp:
        return None
    cands = [Path(sp)] if Path(sp).is_absolute() else []
    bases = [CFG.path(b) for b in CFG.get("paths.feedback_pdf_bases") or []] + [CFG.base, REPO]
    if f.get("source_path"):
        bases.append(Path(f["source_path"]).parent)
    cands += [b / sp for b in bases] + [b / Path(sp).name for b in bases]
    for p in cands:
        if p.suffix.lower() == ".pdf" and p.exists():
            return p
    return None


def counts(items: list[dict]) -> dict:
    c = {k: 0 for k in FEEDBACK_STATUS}
    for f in items:
        c[f["status"]] = c.get(f["status"], 0) + 1
    c["total"] = len(items)
    return c


# ---------------------------------------------------------------------- export
def export_md(store: Store, tex_root: Path, path: Path | None = None) -> tuple[Path, str]:
    """data/feedback_status.md: per reviewer and chapter, grouped by section, with status and the user's responses."""
    path = Path(path or store.path.parent / "feedback_status.md")
    items = locate(store, tex_root, store.feedback())
    groups: dict[tuple, list[dict]] = {}
    for f in items:
        groups.setdefault((f["reviewer"], f["chapter"] or 0, f["chapter_file"], f["source_file"]), []).append(f)
    c = counts(items)
    L = ["# Supervisor feedback: status", "",
         f"Exported {now()} from citeditor. {c['total']} items: {c['open']} open, {c['addressed']} addressed, "
         f"{c['wont_fix']} won't fix, {c['discuss']} to discuss.", ""]
    for (rev, ch, fname, src), fs in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0], kv[0][3])):
        cc = counts(fs)
        L += [f"## {rev}: Chapter {ch} ({fname})" if ch else f"## {rev}: {fname}", ""]
        pdf = fs[0].get("source_pdf")
        L += [f"Source: {Path(pdf).name if pdf else src}. {cc['total']} items: {cc['open']} open, "
              f"{cc['addressed']} addressed, {cc['wont_fix']} won't fix, {cc['discuss']} to discuss.", ""]
        general = [f for f in fs if f["general"]]
        located = sorted([f for f in fs if not f["general"] and not f["orphaned"]],
                         key=lambda f: (f["unit_start"], f["ord"] or 0))
        lost = [f for f in fs if not f["general"] and f["orphaned"]]
        sections: list[tuple[str, list[dict]]] = []
        for f in located:
            if not sections or sections[-1][0] != f["section"]:
                sections.append((f["section"], []))
            sections[-1][1].append(f)
        if general:
            sections.insert(0, ("Chapter-level", general))
        if lost:
            sections.append(("Not found in the current text", lost))
        for name, sfs in sections:
            L += [f"### {name or '(start)'}", ""]
            for f in sfs:
                L += _item_md(f)
    txt = "\n".join(L).rstrip() + "\n"
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(txt)
    os.replace(tmp, path)
    return path, txt


def _item_md(f: dict) -> list[str]:
    bits = [f"p. {f['page']}" if f.get("page") else None, f.get("category"),
            f"line {f['current_line']}" if f.get("current_line") else None]
    head = f"- **{f['item_id']}** ({', '.join(b for b in bits if b)}): **{STATUS_LABEL.get(f['status'], f['status'])}**"
    L = [head]
    comment = (f.get("comment") or "").strip() or "(highlight only, no comment)"
    L += ["  > " + ln if ln.strip() else "  >" for ln in comment.splitlines()]
    if f.get("marked_text"):
        L.append(f"  - Marked: \"{f['marked_text']}\"")
    resp = (f.get("response") or "").strip()
    if resp:
        L.append("  - Response: " + resp.replace("\n", "\n    "))
    L.append("")
    return L


# ---------------------------------------------------------------------- CLI
def fold(s: str) -> str:
    """Case- and accent-insensitive form for matching names typed on the command line ('renee' = 'Renée')."""
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c)).casefold()


def fmt(f: dict) -> str:
    loc = ("chapter-level" if f["general"] else f"line {f['current_line']}" if f.get("current_line")
           else "NOT FOUND in the current text")
    guess = f.get("addressed_guess")
    if guess and f.get("addressed_reason"):
        guess = f"{guess} ({f['addressed_reason']})"
    bits = [f"category: {f['category']}" if f.get("category") else None,
            f"PDF p. {f['page']}" if f.get("page") else None, f"guess: {guess}" if guess else None]
    L = [f"## Feedback {f['item_id']} (#{f['id']}) [{f['status']}] {f['reviewer']}, {f['chapter_file']}, {loc}"]
    if any(bits):
        L.append("- " + " · ".join(b for b in bits if b))
    if f.get("section"):
        L.append(f"- section: {f['section']}")
    if f.get("sentence"):
        L.append(f"- sentence: {f['sentence']}")
    if f.get("marked_text"):
        L.append(f"- marked: \"{f['marked_text']}\"")
    L += ["", "Comment (verbatim):", "", *["> " + ln for ln in (f.get("comment") or "").splitlines()], ""]
    if f.get("summary"):
        L.append(f"Summary: {f['summary']}")
    if f.get("response"):
        L.append(f"User's response: {f['response']}")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(DATA / "citeditor.sqlite"))
    ap.add_argument("--tex-root", default=None, help="default: the tex root the server/importer last used")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("--status", choices=FEEDBACK_STATUS)
    p.add_argument("--reviewer", help="case- and accent-insensitive, part of the name is enough")
    p.add_argument("--chapter", type=int)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("show")
    p.add_argument("ref")
    p = sub.add_parser("status")
    p.add_argument("ref")
    p.add_argument("status", choices=FEEDBACK_STATUS)
    p = sub.add_parser("respond")
    p.add_argument("ref")
    p.add_argument("text")
    p = sub.add_parser("export")
    p.add_argument("--out", default=None, help="default: data/feedback_status.md next to the db")
    a = ap.parse_args(argv)
    store = Store(a.db)
    tex_root = Path(a.tex_root or store.meta_get("tex_root") or CHAPTERS_DIR)
    from .comments import write_inbox
    store.on_comments_change = lambda: write_inbox(store, tex_root)
    if a.cmd == "list":
        fs = locate(store, tex_root, store.feedback())
        fs = [f for f in fs if (not a.status or f["status"] == a.status) and
              (not a.reviewer or fold(a.reviewer) in fold(f["reviewer"])) and
              (not a.chapter or f["chapter"] == a.chapter)]
        if a.json:
            print(json.dumps([public(f) for f in fs], indent=1, ensure_ascii=False))
        else:
            print("\n".join(fmt(f) for f in fs) if fs else "no feedback items")
    elif a.cmd in ("show", "status", "respond"):
        f = store.feedback_item(a.ref)
        if not f:
            sys.exit(f"no (unique) feedback item {a.ref}")
        if a.cmd == "status":
            store.set_feedback_status(f["id"], a.status)
            print(f"{f['item_id']}: {a.status}")
        elif a.cmd == "respond":
            store.set_feedback_response(f["id"], a.text)
            print(f"{f['item_id']}: response stored")
        else:
            print(fmt(locate(store, tex_root, [f])[0]))
    elif a.cmd == "export":
        path, _ = export_md(store, tex_root, Path(a.out) if a.out else None)
        print(f"written {path}")


if __name__ == "__main__":
    main()
