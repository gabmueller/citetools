"""citetools — from a LaTeX document and a folder of PDFs to citation suggestions per sentence, in one command."""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from citetools_cli import CITEDITOR, REPO
from citetools_cli.project import Project, rel, tool_env

EPILOG = """\
project folder convention:
  <folder>/papers/          drop the PDFs of relevant papers here (any file names)
  <folder>/*.tex            the document: a main .tex with \\documentclass and its \\input/\\include'd
                            chapters, or loose chapter files in <folder>/ or <folder>/chapters/
  bibliography              the .bib named by \\addbibresource / \\bibliography, else a .bib in the folder,
                            else an empty references.bib is created next to the document
  <folder>/citetools.toml   written by `init` (edit freely); content goes to <folder>/.citetools/
  <folder>/.env             optional API keys: OPENALEX_API_KEY, CONTACT_EMAIL, SEMANTIC_SCHOLAR_API_KEY

examples:
  uv run citetools start ~/my-paper --quick      first look: small pool (~150 papers), then the editor
  uv run citetools run ~/my-paper                grow to the full pool (~600 papers); re-run to continue
  uv run citetools status ~/my-paper
"""


def say(*args):
    """print, flushed (progress stays visible when the output is piped or logged)."""
    print(*args, flush=True)


def project_of(a) -> Project:
    folder = Path(a.folder).expanduser().resolve()
    if not folder.is_dir():
        raise SystemExit(f"citetools: folder not found: {folder}")
    return Project(folder)


# ------------------------------------------------------------------ init
def cmd_init(a, echo=say) -> int:
    from citetools_cli.detect import detect
    from citetools_cli.project import write_config
    from citetools_cli.topics import chapters_tex, derive
    p = project_of(a)
    if p.config.exists() and not a.force:
        echo(f"{p.config} exists — keeping it (use --force to regenerate it from the document).")
        return 0
    doc = detect(p.folder, Path(a.doc).expanduser() if a.doc else None, Path(a.bib).expanduser() if a.bib else None)
    for w in doc.warnings:
        echo(f"warning: {w}")
    if not doc.chapters:
        return 2
    papers = Path(a.papers).expanduser().resolve() if a.papers else p.folder / "papers"
    if not a.papers:
        papers.mkdir(exist_ok=True)
    write_config(p, doc, papers, force=True)

    echo(f"Document: {rel(doc.main, p.folder) if doc.main else 'loose chapter files'} — {len(doc.chapters)} chapter(s)")
    for n, c in enumerate(doc.chapters, start=1):
        echo(f"  {n}. {c.title}  ({rel(c.path, p.folder)})")
    echo(f"Bibliography: {rel(doc.bib, p.folder)} — " + ("created (empty); the editor adds entries here"
                                                          if doc.bib_created else f"{doc.bib_entries} entries"))

    # the dropped PDFs (subprocess: refengine's lib reads the config at import)
    pdfs = sorted(x for x in papers.rglob("*") if x.suffix.lower() == ".pdf") if papers.is_dir() else []
    man = {}
    if pdfs:
        echo(f"Identifying {len(pdfs)} PDF(s) in {rel(papers, p.folder)}/" + (" (offline)" if a.offline else " via OpenAlex") + " ...")
        cmd = [sys.executable, "-m", "citetools_cli.ingest", "--papers", str(papers), "--manifest", str(p.manifest)]
        if a.offline:
            cmd.append("--offline")
        env = tool_env(p.config)
        r = subprocess.run(cmd, cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if r.returncode != 0:
            echo("  could not read the PDFs:\n" + r.stderr[-2000:])
        else:
            man = json.loads(r.stdout.strip().splitlines()[-1]).get("papers", {})
        for e in sorted(man.values(), key=lambda e: e["file"]):
            if e["status"] == "resolved":
                au = (e.get("authors") or ["?"])[0].split()[-1] if e.get("authors") else "?"
                echo(f"  ✓ {e['file']} → {e['key']}: {au} {e.get('year') or ''}, \"{(e.get('title') or '')[:80]}\" (via {e['via']})")
            else:
                echo(f"  ? {e['file']} → {e['key']}: not identified" + (f" ({e['error']})" if e.get("error") else
                     " — kept with a key from the file name; add a DOI to its metadata or rename it to its arXiv id"))
    else:
        echo(f"No PDFs in {rel(papers, p.folder)}/ — drop the papers you know are relevant there (optional, but they "
             f"make the pool much better), then run `citetools init {a.folder} --force` or just `citetools run`.")

    # field of research for the model prompts: the most common OpenAlex field of the dropped papers
    fields = [e.get("field") for e in man.values() if e.get("field")]
    field = max(sorted(set(fields)), key=fields.count).lower() if fields else ""
    if field:
        write_config(p, doc, papers, field=field, force=True)

    if p.topics.exists() and not a.force:
        echo(f"Topics: keeping {rel(p.topics, p.folder)}")
    else:
        tp = derive(chapters_tex([(n, c.title, c.path) for n, c in enumerate(doc.chapters, start=1)]),
                    list(man.values()), quick=a.quick)
        p.topics.write_text(json.dumps(tp, indent=1, ensure_ascii=False))
        nq = sum(len(t["queries"]) for t in tp["topics"].values())
        echo(f"Topics: {len(tp['topics'])} topics, {nq} search queries → {rel(p.topics, p.folder)} (edit it before `run` if you like)")
        for name, t in tp["topics"].items():
            echo(f"  {name}: " + " | ".join(t["queries"]))
    echo(f"Config: {rel(p.config, p.folder)} (content in {rel(p.content, p.folder)}/, git-ignored)")
    if not getattr(a, "_from_start", False):
        echo(f"Next: uv run citetools run {a.folder}" + (" --quick" if a.quick else "")
             + f"   (then: uv run citetools editor {a.folder})")
    return 0


# ------------------------------------------------------------------ run / status
def cmd_run(a, echo=say) -> int:
    from citetools_cli.pipeline import run
    p = project_of(a)
    if not p.config.exists():
        echo(f"No {p.config.name} in {p.folder}: run `citetools init {a.folder}` first (or `citetools start`).")
        return 2
    run(p, quick=a.quick, target=a.target, claims_minutes=a.claims_minutes, verbose=a.verbose, echo=echo)
    return 0


def cmd_status(a, echo=say) -> int:
    from citetools_cli.pipeline import ollama_advice, ollama_check, status
    p = project_of(a)
    if not p.config.exists():
        echo(f"Not initialised: run `citetools init {a.folder}`.")
        return 2
    st = status(p)
    if a.json:
        echo(json.dumps(st, indent=1))
        return 0
    echo(f"Project {p.folder} (config {p.config.name}; last run: {st['last_run'] or 'never'})")
    echo(f"  chapters: {len(st['chapters'])}; your PDFs: {st['dropped_pdfs']} ({st['dropped_identified']} identified); "
         f"topics: {st['topics']} ({st['queries']} queries)")
    echo(f"  pool: {st['papers']} papers, {st['candidates']} graph candidates, {st['selected']} selected")
    echo(f"  PDFs: {st['pdf_ok']} available, {st['pdf_missing']} not downloadable, {st['pdf_pending']} not tried yet")
    echo(f"  text: {st['text_done']} papers; claims: {st['claims_done']}; index: {st['units']} passages, "
         f"{st['vectors']} with vectors")
    for n, title in st["chapters"].items():
        s = st["shortlists"].get(n)
        echo(f"  chapter {n} ({title}): " + (f"{s['sentences']} sentences, {s['suggestions']} suggestions" if s else "not matched yet"))
    for line in ollama_advice(ollama_check(p.load())):
        echo("  " + line)
    return 0


# ------------------------------------------------------------------ editor
def free_port(start: int) -> int:
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def editor_command(p: Project, port: int | None = None, browser: bool = True) -> tuple[list[str], dict, int]:
    from citetools_cli.pipeline import ollama_check
    cfg = p.load()
    port = free_port(port or int(cfg.get("citeditor.port") or 8765))
    oc = ollama_check(cfg)
    cmd = [sys.executable, "-m", "citeditor", "--import", "--port", str(port)]
    if browser:
        cmd.append("--open")
    if not oc["have"]["embed"]:
        cmd.append("--no-live")
    elif not oc["have"]["judge"]:
        cmd.append("--no-judge")
    return cmd, tool_env(p.config), port


def cmd_editor(a, echo=say) -> int:
    p = project_of(a)
    if not p.config.exists():
        echo(f"Not initialised: run `citetools init {a.folder}`.")
        return 2
    cmd, env, port = editor_command(p, a.port, browser=not a.no_browser)
    echo(f"Editor: http://127.0.0.1:{port}  (Ctrl-C to stop). In VS Code instead: install the extension from vscode/ "
         f"and set citeditor.config to {p.config}.")
    try:
        return subprocess.call(cmd, cwd=CITEDITOR, env=env)
    except KeyboardInterrupt:
        return 0


def cmd_start(a, echo=say) -> int:
    p = project_of(a)
    t0 = time.time()
    if not p.config.exists() or a.force:
        a._from_start = True
        rc = cmd_init(a, echo)
        if rc != 0:
            return rc
        echo("")
    else:
        echo(f"Using {p.config} (delete it or pass --force to re-detect the document).")
    cmd_run(a, echo)
    echo(f"Total {time.time() - t0:.0f} s. Opening the editor ...")
    return cmd_editor(a, echo)


# ------------------------------------------------------------------ argument parsing
def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="citetools", description=__doc__, epilog=EPILOG,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def common(sp, detect=False, run=False, editor=False):
        sp.add_argument("folder", help="project folder (document, papers/, citetools.toml)")
        if detect:
            sp.add_argument("--doc", help="the document: a .tex file or folder elsewhere (default: found in <folder>)")
            sp.add_argument("--papers", help="folder with your PDFs (default: <folder>/papers)")
            sp.add_argument("--bib", help="bibliography file (default: from the document, or a .bib in the folder)")
            sp.add_argument("--force", action="store_true", help="regenerate citetools.toml and topics.json")
            sp.add_argument("--offline", action="store_true", help="do not look the PDFs up on OpenAlex")
        if detect or run:
            sp.add_argument("--quick", action="store_true", help="small pool for a first look (~150 papers, fewer searches)")
        if run:
            sp.add_argument("--target", type=int, help="pool size (default 600; --quick 150)")
            sp.add_argument("--claims-minutes", type=float,
                            help="time for the local claim extraction per run (default 20; --quick 5; 0 = skip)")
            sp.add_argument("-v", "--verbose", action="store_true", help="show the stage scripts' output")
        if editor:
            sp.add_argument("--port", type=int, help="editor port (default citeditor.port, 8765, or the next free one)")
            sp.add_argument("--no-browser", action="store_true", help="do not open a browser")

    common(sub.add_parser("start", help="init (if needed) + run + open the editor", epilog=EPILOG,
                          formatter_class=argparse.RawDescriptionHelpFormatter), detect=True, run=True, editor=True)
    common(sub.add_parser("init", help="detect the document, identify the PDFs, write the config and topics",
                          epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter), detect=True)
    common(sub.add_parser("run", help="build the pool and match every chapter (resumable; re-run to continue)"), run=True)
    sp = sub.add_parser("status", help="what has been done so far")
    common(sp)
    sp.add_argument("--json", action="store_true")
    common(sub.add_parser("editor", help="open the browser editor on the folder's config"), editor=True)
    return ap


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    fn = {"start": cmd_start, "init": cmd_init, "run": cmd_run, "status": cmd_status, "editor": cmd_editor}[a.cmd]
    try:
        return fn(a) or 0
    except KeyboardInterrupt:
        say("\ninterrupted — `citetools run` continues where it stopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
