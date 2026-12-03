"""`citetools run`: the refengine stages in order, with plain-language progress, resumable (state in .citetools/).

Stages: your PDFs -> bibliography seeds -> topic searches -> citation graph -> ranking + selection -> PDF download ->
text -> claims (local model) -> index -> match every chapter. Each stage is a refengine script run as a subprocess with
CITETOOLS_CONFIG pointing at the project's config; output goes to .citetools/logs/run.log. Stages whose input did not
change since the last run are skipped; the incremental ones (searches, downloads, text, claims, index) only do what is
left. Without ollama (or with missing models) the run continues with what works (BM25-only retrieval, no judge).
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx

from citetools_cli import REFENGINE, REPO
from citetools_cli.project import Project, tool_env

DEFAULT_TARGET, QUICK_TARGET = 600, 150


# ------------------------------------------------------------------ ollama
def ollama_check(cfg) -> dict:
    """{'url', 'reachable', 'have': {role: bool}, 'missing': [model names]} for the three configured models."""
    url = os.environ.get("OLLAMA_URL") or cfg.get("ollama.url")
    roles = {"embed": cfg.get("ollama.embed_model"), "generate": cfg.get("ollama.generate_model"),
             "judge": cfg.get("ollama.judge_model")}
    out = {"url": url, "reachable": False, "have": {r: False for r in roles}, "missing": list(roles.values()),
           "models": roles}
    try:
        r = httpx.get(f"{url}/api/tags", timeout=3)
        names = {m.get("name", "") for m in r.json().get("models", [])}
    except Exception:  # noqa: BLE001
        return out
    names |= {n.removesuffix(":latest") for n in names}
    out["reachable"] = True
    out["have"] = {r: (m in names or f"{m}:latest" in names) for r, m in roles.items()}
    out["missing"] = [m for r, m in roles.items() if not out["have"][r]]
    return out


def ollama_advice(oc: dict) -> list[str]:
    if not oc["reachable"]:
        lines = [f"ollama is not reachable at {oc['url']} — install it from https://ollama.com, start it, and pull the models:"]
        lines += [f"    ollama pull {m}" for m in oc["models"].values()]
    elif oc["missing"]:
        lines = ["ollama models missing — pull them with:"] + [f"    ollama pull {m}" for m in oc["missing"]]
    else:
        return []
    lines.append("Continuing without them: keyword (BM25) matching only, no claim extraction, no judge. Re-run "
                 "`citetools run` after pulling the models to upgrade the results.")
    return lines


# ------------------------------------------------------------------ helpers
class Runner:
    def __init__(self, project: Project, verbose: bool = False, echo=None):
        self.p = project
        self.cfg = project.load()
        self.verbose = verbose
        self.echo = echo
        self.p.logs.mkdir(parents=True, exist_ok=True)
        self.env = tool_env(project.config)

    @property
    def data(self) -> Path:
        return self.cfg.refengine_data

    def script(self, args: list[str], env: dict | None = None, module: bool = False, capture: bool = False):
        """Run a refengine script (or `-m module` from the repo root); output to the run log (and the terminal with -v)."""
        cmd = [sys.executable] + (["-m"] if module else []) + args
        cwd = REPO if module else REFENGINE
        with open(self.p.logs / "run.log", "a") as log:
            log.write(f"\n$ {' '.join(args)}\n")
            log.flush()
            if capture:
                r = subprocess.run(cmd, cwd=cwd, env=env or self.env, stdout=subprocess.PIPE, stderr=log, text=True)
                return r.returncode, r.stdout
            if self.verbose:
                proc = subprocess.Popen(cmd, cwd=cwd, env=env or self.env, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True)
                for line in proc.stdout:
                    log.write(line)
                    print("    " + line.rstrip(), flush=True)
                return proc.wait(), ""
            r = subprocess.run(cmd, cwd=cwd, env=env or self.env, stdout=log, stderr=subprocess.STDOUT)
            return r.returncode, ""

    def q(self, sql: str, db: str = "refpool.sqlite", default=0):
        f = self.data / db
        if not f.exists():
            return default
        try:
            con = sqlite3.connect(f, timeout=60)
            v = con.execute(sql).fetchone()[0]
            con.close()
            return v if v is not None else default
        except sqlite3.Error:
            return default


def file_hash(*paths: Path) -> str:
    h = hashlib.sha1()
    for p in paths:
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(b"-")
    return h.hexdigest()[:16]


# ------------------------------------------------------------------ the run
def run(project: Project, quick: bool = False, target: int | None = None, claims_minutes: float | None = None,
        verbose: bool = False, echo=None) -> dict:
    echo = echo or (lambda *a: print(*a, flush=True))
    R = Runner(project, verbose, echo)
    cfg = R.cfg
    target = target or (QUICK_TARGET if quick else DEFAULT_TARGET)
    if claims_minutes is None:
        claims_minutes = 5 if quick else 20
    state = project.read_state()
    oc = ollama_check(cfg)
    for line in ollama_advice(oc):
        echo(line)
    no_embed, no_gen, no_judge = not oc["have"]["embed"], not oc["have"]["generate"], not oc["have"]["judge"]
    chapters = cfg.chapters
    n_stages = 9
    timings = {}
    t_all = time.time()

    def stage(i, label):
        echo(f"[{i}/{n_stages}] {label} ...")
        return time.time()

    def done(name, t0, msg, rc=0):
        dt = time.time() - t0
        timings[name] = round(dt, 1)
        flag = "" if rc == 0 else f"  (exit {rc}; details in {project.logs / 'run.log'}; re-run to continue)"
        echo(f"      {msg} ({fmt_t(dt)}){flag}")

    # 1. dropped PDFs
    papers = project.papers_dir(cfg)
    t0 = stage(1, f"Reading your PDFs in {papers}")
    rc, out = R.script(["citetools_cli.ingest", "--papers", str(papers), "--manifest", str(project.manifest)],
                       module=True, capture=True)
    man = {}
    try:
        man = json.loads(out.strip().splitlines()[-1]).get("papers", {}) if out.strip() else {}
    except ValueError:
        pass
    nres = sum(e["status"] == "resolved" for e in man.values())
    done("papers", t0, f"{len(man)} PDFs, {nres} identified", rc)

    # 2. bibliography seeds
    t0 = stage(2, "Adding the papers of your bibliography")
    bib = cfg.thesis_path("bib")
    h = file_hash(bib) if bib else "-"
    if state.get("core") == h:
        done("core", t0, "bibliography unchanged, skipped")
    else:
        rc, _ = R.script(["s1_seed_core.py"])
        if rc == 0:
            state["core"] = h
            project.write_state(state)
        n_bib = R.q("SELECT count(*) FROM origins WHERE origin='thesis_bib'")
        done("core", t0, f"{n_bib} bibliography entries in the pool", rc)

    # 3. topic searches
    topics = json.loads(cfg.topics.read_text()).get("topics", {}) if cfg.topics.exists() else {}
    nq = sum(len(t.get("queries", [])) for t in topics.values())
    t0 = stage(3, f"Searching OpenAlex ({nq} queries from {cfg.topics.name})")
    rc, _ = R.script(["s1_seed_search.py", "--no-memory"])
    done("search", t0, f"{R.q('SELECT count(*) FROM papers')} papers in the pool", rc)

    # 4. citation graph, 5. ranking + selection (skipped when seeds, topics and target are unchanged)
    sig = f"{R.q('SELECT count(*) FROM papers WHERE tier=0')}:{file_hash(cfg.topics)}"
    t0 = stage(4, "Following the citation graph (references and citing papers of your papers and bibliography)")
    env = dict(R.env, REFENGINE_MAX_CAND=str(3000 if quick else 12000))
    if state.get("expand") == sig:
        done("expand", t0, "seeds unchanged, skipped")
        rc4 = 0
    else:
        rc4, _ = R.script(["s2_expand.py", "fetch_oc"], env=env)
        done("expand", t0, f"{R.q('SELECT count(*) FROM cand')} candidate papers", rc4)
    t0 = stage(5, f"Ranking the candidates and selecting ~{target} papers")
    if state.get("select") == f"{sig}:{target}" and rc4 == 0:
        done("select", t0, "unchanged, skipped")
    else:
        rc, _ = R.script(["s2_expand.py", "score"] + (["--no-embed"] if no_embed else []))
        if rc == 0:
            rc, _ = R.script(["s2_expand.py", "select", "--target", str(target)])
        if rc == 0 and rc4 == 0:
            state["expand"] = sig
            state["select"] = f"{sig}:{target}"
            project.write_state(state)
        done("select", t0, f"{R.q('SELECT count(*) FROM papers WHERE selected=1')} papers selected", rc)

    # 6. PDFs
    pending = R.q("SELECT count(*) FROM papers WHERE selected=1 AND pdf_status IS NULL")
    t0 = stage(6, f"Downloading open-access PDFs ({pending} to try)")
    rc, _ = R.script(["s3_download.py", "--workers", "8"])
    ok = R.q("SELECT count(*) FROM papers WHERE selected=1 AND pdf_status='ok'")
    man_n = R.q("SELECT count(*) FROM papers WHERE selected=1 AND pdf_status='manual'")
    done("download", t0, f"{ok} PDFs available, {man_n} not downloadable (list: {cfg.refengine_out / 'missing_pdfs.csv'})", rc)

    # 7. text
    t0 = stage(7, "Extracting text from the PDFs")
    rc, _ = R.script(["s4_text.py", "--workers", "4"])
    n_sent = R.q("SELECT count(*) FROM sentences", "text.sqlite")
    n_txt = R.q("SELECT count(*) FROM text_done WHERE status='ok'", "text.sqlite")
    done("text", t0, f"{n_sent} sentences from {n_txt} papers", rc)

    # 8. claims + index
    t0 = stage(8, "Reading the papers' own claims (local model) and building the search index")
    if no_gen or claims_minutes <= 0:
        R.script(["s5_claims.py", "--limit", "0"])  # creates the tables, no model calls
        msg = "claims skipped"
    else:
        rc, _ = R.script(["s5_claims.py", "--max-minutes", str(claims_minutes)])
        left = (R.q("SELECT count(*) FROM text_done WHERE status='ok'", "text.sqlite")
                - R.q("SELECT count(*) FROM claims_done", "text.sqlite"))
        msg = f"claims for {R.q('SELECT count(*) FROM claims_done', 'text.sqlite')} papers" + (
            f" ({left} left: `citetools run` continues)" if left > 0 else "")
    rc, _ = R.script(["s6_index.py"] + (["--no-embed"] if no_embed else []))
    done("claims_index", t0, f"{msg}; index of {R.q('SELECT count(*) FROM units', 'text.sqlite')} passages"
                             + (" (BM25 only)" if no_embed else ""), rc)

    # 9. match
    t0 = stage(9, f"Matching every sentence of {len(chapters)} chapter(s) against the pool")
    results = {}
    flags = (["--no-embed"] if no_embed else []) + (["--no-judge"] if no_judge else []) + (
        ["--top-papers", "8"] if quick else [])
    for n, ch in chapters.items():
        t1 = time.time()
        f = cfg.refengine_out / "shortlist" / f"ch{n}.json"
        if no_judge and judged(f):  # never replace a model-judged shortlist by a keyword-only one
            echo(f"      chapter {n} ({ch.title}): kept the existing shortlist (made with the local judge; "
                 f"no judge available now)")
            continue
        rc, _ = R.script(["s7_match.py"] + flags, env=dict(R.env, REFENGINE_CHAPTER=str(n)))
        try:
            sl = json.loads(f.read_text())
            results[n] = (len(sl), sum(len(s.get("candidates", [])) for s in sl))
            echo(f"      chapter {n} ({ch.title}): {results[n][0]} sentences, {results[n][1]} suggestions "
                 f"({fmt_t(time.time() - t1)})" + ("" if rc == 0 else f" (exit {rc})"))
        except (OSError, ValueError):
            echo(f"      chapter {n} ({ch.title}): no shortlist (exit {rc}; see {project.logs / 'run.log'})")
    timings["match"] = round(time.time() - t0, 1)
    echo(f"Done in {fmt_t(time.time() - t_all)}.")
    echo("Optional, later: a Claude review of the suggestions (supports / qualifies, checked quotes) — see "
         "refengine/README.md, stage 8 (needs Claude Code).")
    state["last_run"] = time.strftime("%Y-%m-%d %H:%M")
    state["timings"] = timings
    project.write_state(state)
    return {"timings": timings, "matched": results, "ollama": oc}


def judged(f: Path) -> bool:
    """Was this shortlist made with the local judge (any p_support set)?"""
    try:
        return any(c.get("p_support") is not None for s in json.loads(f.read_text()) for c in s.get("candidates", []))
    except (OSError, ValueError):
        return False


def fmt_t(s: float) -> str:
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.1f} min"


# ------------------------------------------------------------------ status
def status(project: Project) -> dict:
    R = Runner(project)
    cfg = R.cfg
    man = json.loads(project.manifest.read_text()).get("papers", {}) if project.manifest.exists() else {}
    topics = json.loads(cfg.topics.read_text()).get("topics", {}) if cfg.topics.exists() else {}
    st = {
        "config": str(project.config),
        "chapters": {n: c.title for n, c in cfg.chapters.items()},
        "dropped_pdfs": len(man),
        "dropped_identified": sum(e.get("status") == "resolved" for e in man.values()),
        "topics": len(topics), "queries": sum(len(t.get("queries", [])) for t in topics.values()),
        "papers": R.q("SELECT count(*) FROM papers"),
        "candidates": R.q("SELECT count(*) FROM cand"),
        "selected": R.q("SELECT count(*) FROM papers WHERE selected=1"),
        "pdf_ok": R.q("SELECT count(*) FROM papers WHERE selected=1 AND pdf_status='ok'"),
        "pdf_missing": R.q("SELECT count(*) FROM papers WHERE selected=1 AND pdf_status='manual'"),
        "pdf_pending": R.q("SELECT count(*) FROM papers WHERE selected=1 AND pdf_status IS NULL"),
        "text_done": R.q("SELECT count(*) FROM text_done WHERE status='ok'", "text.sqlite"),
        "claims_done": R.q("SELECT count(*) FROM claims_done", "text.sqlite"),
        "units": R.q("SELECT count(*) FROM units", "text.sqlite"),
        "vectors": R.q("SELECT count(*) FROM vec", "text.sqlite"),
        "shortlists": {},
        "last_run": project.read_state().get("last_run"),
    }
    for n in cfg.chapters:
        f = cfg.refengine_out / "shortlist" / f"ch{n}.json"
        if f.exists():
            try:
                sl = json.loads(f.read_text())
                st["shortlists"][n] = {"sentences": len(sl), "suggestions": sum(len(s.get("candidates", [])) for s in sl)}
            except ValueError:
                pass
    return st
