"""Comments for Claude: list with full context, reply, resolve. Also regenerates data/comments_inbox.md.

  uv run python -m citeditor.comments list [--open] [--json]
  uv run python -m citeditor.comments show <id>
  uv run python -m citeditor.comments reply <id> "text" [--by claude]
  uv run python -m citeditor.comments resolve <id>
  uv run python -m citeditor.comments reopen <id>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .anchor import resolve
from .segment import segment
from .store import CHAPTERS_DIR, DATA, Store, now


def contexts(store: Store, tex_root: Path, comments: list[dict]) -> list[dict]:
    """Attach current line, sentence plain text + raw tex, suggestion and notes to each comment."""
    by_file: dict[str, list[dict]] = {}
    for c in comments:
        by_file.setdefault(c["chapter_file"], []).append(c)
    out = []
    for fname, cs in by_file.items():
        p = Path(tex_root) / fname
        text = p.read_text() if p.exists() else ""
        units = segment(text)
        res = resolve([(c["anchor"], c["line_hint"]) for c in cs if c["anchor"]], units)
        notes = store.notes(fname)
        for c in cs:
            m = res.get((c["anchor"], c["line_hint"]))
            u = m.unit if m else None
            d = dict(c)
            d["current_line"] = u.line if u else None
            d["sentence"] = u.plain if u else None
            d["sentence_tex"] = text[u.start:u.end] if u else None
            d["section"] = u.section if u else None
            d["existing_cites"] = u.cites if u else []
            d["orphaned"] = u is None
            f = store.feedback_item(c["feedback_id"]) if c.get("feedback_id") else None
            d["feedback"] = None if not f else {k: f[k] for k in (
                "id", "fid", "item_id", "reviewer", "chapter", "page", "category", "comment", "marked_text",
                "pdf_context", "summary", "addressed_guess", "addressed_reason", "status", "response", "general")}
            if f and f["general"]:
                d["orphaned"] = False       # chapter-level feedback: no sentence by design
            s = store.suggestion(c["suggestion_id"]) if c.get("suggestion_id") else None
            d["suggestion"] = None if not s else {k: s[k] for k in (
                "id", "key", "title", "authors", "year", "verdict", "confidence", "source", "status", "reasoning",
                "quote", "page", "span", "doi", "arxiv")}
            d["notes"] = [n["text"] for n in notes if n["anchor"] == c["anchor"] and
                          (n["suggestion_id"] is None or n["suggestion_id"] == c.get("suggestion_id"))]
            out.append(d)
    out.sort(key=lambda d: d["id"])
    return out


def fmt(d: dict) -> str:
    fb = d.get("feedback")
    where = "chapter-level" if fb and fb["general"] else f"line {d['current_line'] or '?'}"
    L = [f"## Comment #{d['id']} [{d['status']}] — {d['chapter_file']}, {where}"
         f"{' (ORPHANED: sentence not found)' if d['orphaned'] else ''}",
         f"- created: {d['created']}", ""]
    if d.get("section"):
        L.append(f"Section: {d['section']}")
    if fb and fb["general"]:
        L.append("Sentence: (none: chapter-level supervisor feedback)")
    else:
        L.append(f"Sentence: {d['sentence'] or d['anchor']}")
    if d.get("sentence_tex"):
        L += ["", "```tex", d["sentence_tex"], "```"]
    if d.get("existing_cites"):
        L.append(f"Already cited: {', '.join(d['existing_cites'])}")
    if d.get("span"):
        L.append(f"Span: \"{d['span']}\"")
    s = d.get("suggestion")
    if s:
        L += ["", f"Suggestion #{s['id']}: {s['key']} ({s['authors'] or ''} {s['year'] or ''}) — {s['title'] or ''}",
              f"  verdict {s['verdict']} / {s['confidence']} / source {s['source']} / status {s['status']}"
              + (f" / span \"{s['span']}\"" if s.get("span") else ""),
              f"  reasoning: {s['reasoning'] or ''}",
              f"  quote (p. {s['page']}): {s['quote'] or ''}"]
    if fb:
        L += ["", f"Supervisor feedback {fb['item_id']} from {fb['reviewer']} (PDF p. {fb['page']}, category "
                  f"{fb['category']}, status {fb['status']}; feedback CLI: `python -m citeditor.feedback show "
                  f"{fb['fid']}`):"]
        L += ["> " + ln for ln in (fb["comment"] or "(highlight only, no comment)").splitlines()]
        if fb.get("marked_text"):
            L.append(f"  marked text: \"{fb['marked_text']}\"")
        if fb.get("summary"):
            L.append(f"  summary: {fb['summary']}")
        if fb.get("pdf_context"):
            L.append(f"  PDF context: {fb['pdf_context']}")
        if fb.get("addressed_guess"):
            L.append(f"  addressed? (automatic guess, unchecked) {fb['addressed_guess']}: {fb['addressed_reason'] or ''}")
        if fb.get("response"):
            L.append(f"  user's response so far: {fb['response']}")
    for n in d.get("notes") or []:
        L.append(f"User note: {n}")
    L += ["", f"**Question:** {d['text']}"]
    if d.get("reply"):
        L += ["", f"**Reply ({d['reply_by']}, {d['replied']}):** {d['reply']}"]
    return "\n".join(L) + "\n"


def write_inbox(store: Store, tex_root: Path, path: Path | None = None):
    path = Path(path or store.path.parent / "comments_inbox.md")
    cs = contexts(store, tex_root, store.comments())
    open_ = [d for d in cs if d["status"] == "open"]
    rest = [d for d in cs if d["status"] != "open"]
    txt = [f"# citeditor comments inbox\n\nRegenerated {now()}. {len(open_)} open, {len(rest)} answered/resolved.\n"
           f"Reply with `uv run python -m citeditor.comments reply <id> \"text\"` "
           f"(from the citeditor directory).\n", "# Open\n"]
    txt += [fmt(d) for d in open_] or ["(none)\n"]
    txt += ["\n# Answered / resolved\n"]
    txt += [fmt(d) for d in rest] or ["(none)\n"]
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text("\n".join(txt))
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(DATA / "citeditor.sqlite"))
    ap.add_argument("--tex-root", default=None, help="default: the tex root the server/importer last used")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("--open", action="store_true")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("show")
    p.add_argument("id", type=int)
    p = sub.add_parser("reply")
    p.add_argument("id", type=int)
    p.add_argument("text")
    p.add_argument("--by", default="claude")
    for c in ("resolve", "reopen"):
        p = sub.add_parser(c)
        p.add_argument("id", type=int)
    a = ap.parse_args(argv)
    store = Store(a.db)
    tex_root = Path(a.tex_root or store.meta_get("tex_root") or CHAPTERS_DIR)
    store.on_comments_change = lambda: write_inbox(store, tex_root)
    if a.cmd == "list":
        cs = contexts(store, tex_root, store.comments(only_open=a.open))
        if a.json:
            print(json.dumps(cs, indent=1, ensure_ascii=False))
        else:
            print("\n".join(fmt(d) for d in cs) if cs else "no comments")
    elif a.cmd == "show":
        c = store.comment(a.id)
        if not c:
            sys.exit(f"no comment #{a.id}")
        print(fmt(contexts(store, tex_root, [c])[0]))
    elif a.cmd == "reply":
        try:
            store.reply_comment(a.id, a.text, a.by)
        except KeyError:
            sys.exit(f"no comment #{a.id}")
        print(f"reply stored for #{a.id} (status answered)")
    elif a.cmd in ("resolve", "reopen"):
        try:
            store.set_comment_status(a.id, "resolved" if a.cmd == "resolve" else "open")
        except KeyError:
            sys.exit(f"no comment #{a.id}")
        print(f"#{a.id} {a.cmd}d")


if __name__ == "__main__":
    main()
