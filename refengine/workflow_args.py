"""Arguments for the Claude review workflow (workflows/review.js) and rendered prompt templates, from the config.

  REFENGINE_CHAPTER=N uv run python workflow_args.py --tag chNfinal --groups '[[12,13],[20,21.02]]' [--baseline TAG]
      -> JSON to pass as the workflow's args
  REFENGINE_CHAPTER=N uv run python workflow_args.py --prompt workflows/prompts/review_prompt.md [--tag chNfinal]
      -> the prompt template with {{PLACEHOLDERS}} filled in (for review rounds run with the Agent tool)
"""
import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from lib import CFG, CH, OUT, ROOT, THESIS, chapter_tex, db
from llm import OLLAMA


def build(tag=None, groups=None, baseline=None) -> dict:
    ch = CFG.chapter(CH)
    try:
        n = db().execute("SELECT count(*) FROM papers WHERE selected=1").fetchone()[0]
        pool = max(100, round(n, -2)) if n else None
    except Exception:  # noqa: BLE001
        pool = None
    own = CFG.own_keys
    a = {
        "tag": tag, "groups": groups or [], "dir": str(ROOT), "out": str(OUT),
        "thesis": {"description": CFG.get("thesis.description"), "affiliation": CFG.get("thesis.affiliation") or "",
                   "field": CFG.get("thesis.field"), "caveat_examples": CFG.get("thesis.caveat_examples") or "",
                   "regime_examples": CFG.get("thesis.regime_examples") or ""},
        "hosts": [urlparse(OLLAMA).netloc],
        "chapter": {"n": CH, "title": ch.title, "path": str(chapter_tex()), "topic": ch.topic or CFG.get("thesis.topic"),
                    "hints": CFG.get(f"chapters.{CH}.review_hints") or ""},
        "own": {"keys": own, "section": CFG.get("own_papers.section") or "",
                "summaries": str(CFG.path(CFG.get("paths.own_summaries")) or Path(CFG.refengine_data) / "own_summaries")},
        "pool_size": pool,
    }
    if baseline:
        a["baseline"] = baseline
    return a


def render(template: str, a: dict) -> str:
    own = a["own"]["keys"]
    vals = {
        "CHAPTER_N": a["chapter"]["n"], "CHAPTER_TITLE": a["chapter"]["title"], "CHAPTER_PATH": a["chapter"]["path"],
        "CHAPTER_TOPIC": a["chapter"]["topic"], "CHAPTER_HINTS": a["chapter"]["hints"],
        "THESIS": a["thesis"]["description"] + f" ({a['thesis']['affiliation'] + '; ' if a['thesis']['affiliation'] else ''}"
                                               f"{a['chapter']['topic']})",
        "FIELD": a["thesis"]["field"], "THESIS_DIR": str(THESIS), "REFENGINE_DIR": a["dir"], "OUT": a["out"],
        "OLLAMA": a["hosts"][0], "POOL_SIZE": f"~{a['pool_size']}" if a["pool_size"] else "several thousand", "TAG": a["tag"] or "<tag>",
        "OWN_KEYS": (f"{own[0]}–{own[-1]}" if len(own) > 1 else own[0]) if own else "(none configured)",
        "OWN_SUMMARIES": a["own"]["summaries"],
    }
    out = re.sub(r"\{\{(\w+)\}\}", lambda m: str(vals.get(m.group(1), m.group(0))), template)
    left = set(re.findall(r"\{\{(\w+)\}\}", out))
    if left:
        raise SystemExit(f"unknown placeholders: {sorted(left)}")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag")
    ap.add_argument("--groups", help="JSON list of line lists")
    ap.add_argument("--baseline")
    ap.add_argument("--prompt", help="template file to render instead of printing the workflow args")
    x = ap.parse_args()
    a = build(x.tag, json.loads(x.groups) if x.groups else [], x.baseline)
    if x.prompt:
        print(render(Path(x.prompt).read_text(), a))
    else:
        print(json.dumps(a, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
