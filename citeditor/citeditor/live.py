"""Hybrid pool search (dense + BM25, reciprocal rank fusion) and the background worker for live suggestions.

The dense index (~600 k float16 vectors from refengine/data/text.sqlite) is cached once as a memory-mapped .npy in
data/index_cache/ so it never sits in RAM as float32; queries run chunk-wise. All refengine databases are opened
read-only. Without ollama or the index, search falls back to BM25 only and live suggestions report "offline".
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import threading
import time
import traceback
from collections import defaultdict
from pathlib import Path

import numpy as np

from .store import CFG, DATA, REF_DATA, REFENGINE, Store

sys.path.insert(0, str(REFENGINE))
try:  # refengine helpers (read only); s7_match imports lib which needs httpx/dotenv
    from s7_match import CRIT_SUP, QUERY_INSTR, STOP, rrf  # type: ignore
    _REF_OK = True
except Exception:  # noqa: BLE001
    _REF_OK = False
    QUERY_INSTR = (f"Instruct: Given a statement from a {CFG.get('thesis.field')} PhD thesis, retrieve passages from scientific papers "
                   "that support or contradict it\nQuery: ")
    CRIT_SUP = ("Does the passage from a published paper provide evidence that supports the thesis statement, so "
                "that the paper could be cited for this statement?")
    STOP = set("a an the of in on at to for from by with and or as is are was were be been this that these those it "
               "its we our which than then thus such can could may might will would not no also only".split())

    def rrf(*lists, k=60):
        sc = defaultdict(float)
        for L in lists:
            for rank, (uid, _) in enumerate(L):
                sc[uid] += 1.0 / (k + rank)
        return sc

CACHE = DATA / "index_cache"
TEXT_DB = REF_DATA / "text.sqlite"
POOL_DB = REF_DATA / "refpool.sqlite"
YN = [("yes", "yes"), ("no", "no")]


def ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def embed(texts: list[str]) -> list[list[float]]:
    from llm import embed as _embed  # type: ignore  (refengine/llm.py)
    return _embed(texts)


def judge(evidence: dict) -> float:
    from llm import jevk5_decide  # type: ignore
    return jevk5_decide(evidence, CRIT_SUP, YN)["yes"]


class Index:
    """float16 memmap of the refengine unit vectors."""

    def __init__(self, log=print):
        self.log = log
        self.M = self.ids = self.pids = None

    def load(self):
        t = ro(TEXT_DB)
        n, mx = t.execute("SELECT count(*), max(unit_id) FROM vec").fetchone()
        CACHE.mkdir(parents=True, exist_ok=True)
        meta_p = CACHE / "meta.json"
        meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
        if meta.get("n_vec") != n or meta.get("max_id") != mx or not (CACHE / "vecs.npy").exists():
            self.log(f"live: building index cache for {n} vectors (one-off)")
            first = t.execute("SELECT v FROM vec LIMIT 1").fetchone()[0]
            dim = len(first) // 2
            cnt = t.execute("SELECT count(*) FROM units u JOIN vec v ON v.unit_id=u.id").fetchone()[0]
            tmp = CACHE / "vecs.tmp.npy"
            M = np.lib.format.open_memmap(tmp, mode="w+", dtype=np.float16, shape=(cnt, dim))
            ids = np.zeros(cnt, dtype=np.int64)
            pids = np.zeros(cnt, dtype=np.int64)
            cur = t.execute("SELECT u.id, u.paper_id, v.v FROM units u JOIN vec v ON v.unit_id=u.id ORDER BY u.id")
            i = 0
            while True:
                rows = cur.fetchmany(20000)
                if not rows:
                    break
                for r in rows:
                    if i >= cnt:
                        break
                    ids[i], pids[i] = r[0], r[1]
                    M[i] = np.frombuffer(r[2], dtype=np.float16)
                    i += 1
            M.flush()
            del M
            tmp.replace(CACHE / "vecs.npy")
            np.save(CACHE / "ids.npy", ids[:i])
            np.save(CACHE / "pids.npy", pids[:i])
            meta_p.write_text(json.dumps({"n_vec": n, "max_id": mx, "rows": i, "dim": dim}))
        self.M = np.load(CACHE / "vecs.npy", mmap_mode="r")
        self.ids = np.load(CACHE / "ids.npy")
        self.pids = np.load(CACHE / "pids.npy")
        self.M = self.M[:len(self.ids)]
        t.close()
        self.log(f"live: index ready ({len(self.ids)} vectors, float16 memmap)")

    def dense(self, q: np.ndarray, k: int = 300, chunk: int = 32768) -> list[tuple[int, float]]:
        best_s, best_i = [], []
        for a in range(0, len(self.ids), chunk):
            s = np.asarray(self.M[a:a + chunk], dtype=np.float32) @ q
            kk = min(k, len(s) - 1)
            top = np.argpartition(-s, kk)[:k] if len(s) > k else np.arange(len(s))
            best_s.append(s[top])
            best_i.append(top + a)
        s = np.concatenate(best_s)
        i = np.concatenate(best_i)
        o = np.argsort(-s)[:k]
        return [(int(self.ids[i[j]]), float(s[j])) for j in o]


def bm25(t: sqlite3.Connection, text: str, k: int = 300) -> list[tuple[int, float]]:
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}", text.lower()) if w not in STOP]
    if not words:
        return []
    q = " OR ".join(f'"{w}"' for w in dict.fromkeys(words))
    try:
        rows = t.execute("SELECT rowid, bm25(units_fts) FROM units_fts WHERE units_fts MATCH ? "
                         "ORDER BY bm25(units_fts) LIMIT ?", (q, k)).fetchall()
    except sqlite3.Error:
        return []
    return [(r[0], -r[1]) for r in rows]


class Searcher:
    def __init__(self, log=print):
        self.log = log
        self.index: Index | None = None
        self.status = "not loaded"
        self.error = ""
        self._t = ro(TEXT_DB) if TEXT_DB.exists() else None
        self._p = ro(POOL_DB) if POOL_DB.exists() else None
        self._papers = None
        self._kinds = None
        self.lock = threading.Lock()

    def papers(self) -> dict:
        if self._papers is None and self._p:
            self._papers = {r["id"]: dict(r) for r in self._p.execute(
                "SELECT id, key, title, year, authors, venue, doi, arxiv, is_review FROM papers")}
            try:
                self._kinds = {r[0]: r[1] for r in self._t.execute("SELECT paper_id, paper_kind FROM claims_done")}
            except sqlite3.Error:
                self._kinds = {}
        return self._papers or {}

    def load_index(self):
        self.status = "loading index"
        try:
            ix = Index(self.log)
            ix.load()
            self.index = ix
            self.status = "ready"
        except Exception as e:  # noqa: BLE001
            self.status = "offline"
            self.error = f"index: {e}"
            self.log(traceback.format_exc())

    def search(self, text: str, k: int = 10, dense: bool = True) -> tuple[list[dict], str]:
        """Top papers with their best passages. Returns (results, mode)."""
        if not self._t:
            return [], "unavailable"
        mode = "hybrid"
        lists = []
        if dense and self.index is not None:
            try:
                q = np.asarray(embed([QUERY_INSTR + text])[0], dtype=np.float32)
                q /= np.linalg.norm(q) or 1.0
                with self.lock:
                    lists.append(self.index.dense(q, 300))
            except Exception as e:  # noqa: BLE001
                mode = "bm25 (embedding offline)"
                self.error = f"embed: {e}"
                self.status = "offline"
        else:
            mode = "bm25 (index not loaded)"
        lists.append(bm25(self._t, text, 300))
        fused = rrf(*lists)
        if not fused:
            return [], mode
        ids = list(fused)[:4000]
        units = {}
        for a in range(0, len(ids), 900):
            part = ids[a:a + 900]
            for r in self._t.execute(f"SELECT id, kind, paper_id, text, page FROM units WHERE id IN "
                                     f"({','.join('?' * len(part))})", part):
                units[r[0]] = r
        per = defaultdict(list)
        for uid, sc in sorted(fused.items(), key=lambda x: -x[1]):
            if uid in units:
                per[units[uid][2]].append((sc, units[uid]))
        papers = self.papers()
        out = []
        for pid, us in sorted(per.items(), key=lambda kv: -kv[1][0][0]):
            p = papers.get(pid)
            if not p:
                continue
            out.append(dict(key=p["key"], title=p["title"], year=p["year"], authors=p["authors"], venue=p["venue"],
                            doi=p["doi"], arxiv=p["arxiv"],
                            is_review=bool(p["is_review"]) or (self._kinds or {}).get(pid) == "review",
                            score=us[0][0],
                            passages=[dict(kind=u[1], text=u[3], page=u[4], score=sc) for sc, u in us[:3]]))
            if len(out) >= k:
                break
        return out, mode


class LiveWorker(threading.Thread):
    """Queue of (file, anchor) -> retrieval for sentences without suggestions; results become source=live."""

    def __init__(self, store: Store, searcher: Searcher, enabled: bool = True, use_judge: bool = True,
                 settle: float = 4.0, per_sentence: int = 5, log=print):
        super().__init__(daemon=True, name="citeditor-live")
        self.s = store
        self.searcher = searcher
        self.enabled = enabled
        self.use_judge = use_judge
        self.settle = settle
        self.per_sentence = per_sentence
        self.log = log
        self.queue: dict[tuple[str, str], dict] = {}
        self.current: dict[str, set] = {}
        self.last_file = ""
        self.seen_files: set[str] = set()
        self.cv = threading.Condition()
        self.done = 0
        self.busy = ""
        self.stop_flag = False

    def status(self) -> dict:
        if not self.enabled:
            st = "off"
        elif self.searcher.status == "ready":
            st = "busy" if self.busy else "ready"
        else:
            st = self.searcher.status
        return {"status": st, "queue": len(self.queue), "done": self.done, "busy": self.busy,
                "error": self.searcher.error}

    def observe(self, fname: str, units: list, mapped_anchors: set):
        """Called after each segmentation: queue units without any suggestion."""
        self.current[fname] = {u.norm for u in units}
        self.last_file = fname
        if not self.enabled:
            return
        # the first look at a file queues its whole backlog; sentences typed later go ahead of any backlog
        bulk = fname not in self.seen_files
        self.seen_files.add(fname)
        with self.cv:
            for u in units:
                if u.kind not in ("sentence", "item", "caption") or len(u.plain.split()) < 6:
                    continue
                if u.norm in mapped_anchors or (fname, u.norm) in self.queue:
                    continue
                if self.s.live_done(fname, u.norm):
                    continue
                self.queue[(fname, u.norm)] = {"plain": u.plain, "line": u.line, "t": time.time(), "bulk": bulk}
            self.cv.notify()

    def pick(self, now: float):
        """Next settled queue item (caller holds self.cv): edited sentences before backlog, the open file first,
        newest first; drops items whose sentence changed again."""
        best, best_k = None, None
        for k, v in list(self.queue.items()):
            if k[1] not in self.current.get(k[0], set()):
                del self.queue[k]   # sentence changed again before we got to it
                continue
            if now - v["t"] < self.settle:
                continue
            prio = (not v.get("bulk"), k[0] == self.last_file, v["t"] if not v.get("bulk") else -v["line"])
            if best_k is None or prio > best_k:
                best, best_k = (k, v), prio
        return best

    def run(self):
        if not self.enabled:
            return
        self.searcher.load_index()
        try:
            embed(["warm up"])
        except Exception as e:  # noqa: BLE001
            if self.searcher.index is not None:
                self.searcher.status = "offline"
            self.searcher.error = f"ollama: {e}"
        while not self.stop_flag:
            item = None
            with self.cv:
                item = self.pick(time.time())
                if item is None:
                    self.cv.wait(timeout=1.0)
                    continue
                del self.queue[item[0]]
            if self.searcher.status != "ready":
                self._retry()
                with self.cv:
                    self.queue.setdefault(item[0], item[1])
                time.sleep(2)
                continue
            try:
                self.process(item[0][0], item[0][1], item[1])
            except Exception as e:  # noqa: BLE001
                self.searcher.error = f"live: {e}"
                self.log(traceback.format_exc())
            finally:
                self.busy = ""

    def _retry(self):
        """Come back online when ollama answers again (checked at most every 30 s)."""
        if self.searcher.index is None or time.time() - getattr(self, "_last_retry", 0) < 30:
            return
        self._last_retry = time.time()
        try:
            embed(["ping"])
            self.searcher.status = "ready"
            self.searcher.error = ""
        except Exception as e:  # noqa: BLE001
            self.searcher.error = f"ollama: {e}"

    def process(self, fname: str, anchor: str, v: dict):
        self.busy = v["plain"][:60]
        res, mode = self.searcher.search(v["plain"], k=8)
        if mode != "hybrid":
            # do not mark as done: retry later when the embedding server is back
            self.searcher.error = mode
            return
        n = 0
        for rank, r in enumerate(res[: max(self.per_sentence, 1) + 3], start=1):
            best = r["passages"][0]
            p = None
            if self.use_judge and rank <= 8:
                try:
                    pp = [(judge({"thesis_statement": v["plain"], "passage": x["text"][:1500],
                                  "paper_title": r["title"] or ""}), x) for x in r["passages"][:2]]
                    p, best = max(pp, key=lambda z: z[0])
                except Exception as e:  # noqa: BLE001
                    self.searcher.error = f"judge: {e}"
                    p = None
            if n >= self.per_sentence:
                break
            if p is not None and p < 0.35:
                continue
            conf = None if p is None else ("high" if p >= 0.8 else "medium" if p >= 0.6 else "low")
            reasoning = f"Live retrieval (hybrid rank {rank})" + (f", judge P(support) = {p:.2f}" if p is not None
                                                                   else ", not judged")
            try:
                authors = json.loads(r["authors"] or "[]")
            except ValueError:
                authors = []
            authors = ", ".join(authors) if len(authors) <= 3 else f"{authors[0]} et al."
            if anchor not in self.current.get(fname, set()):
                break   # the sentence was changed or undone while we searched: do not store results for it
            if self.s.find_suggestion(fname, anchor, None, r["key"]):
                continue
            self.s.insert_suggestion(dict(
                chapter_file=fname, anchor=anchor, anchor_line_hint=v["line"], span=None, key=r["key"],
                title=r["title"], authors=authors, year=r["year"], venue=r["venue"], doi=r["doi"], arxiv=r["arxiv"],
                in_pool=1, verdict="review" if r["is_review"] else ("supports" if (p or 0) >= 0.6 else "background"),
                confidence=conf, reasoning=reasoning, quote=best["text"], page=best["page"],
                quote_check="pool-text", source="live", source_detail=f"live {mode}", rank=rank,
                orig_key=f"live|{fname}|{anchor[:200]}|{r['key']}"), export=False)
            n += 1
        if anchor not in self.current.get(fname, set()):
            self.s.bump()
            return
        self.s.mark_live_done(fname, anchor, n)
        self.done += 1
        self.s.bump()


def analyse_selection(searcher: Searcher, meta, selection: str, sentence: str, k: int = 8,
                      use_judge: bool = True, judge_n: int = 10) -> dict:
    """Live suggestions for a marked part of a sentence: key/author matches of the selection first, then title matches
    (rated on their abstract) and the hybrid retrieval of the selection, the best passages judged by the local JevK5 model (P(support) for the selection). Works without the index/ollama
    (BM25 only, no judge)."""
    t0 = time.time()
    sel = re.sub(r"\s+", " ", selection).strip()
    sent = re.sub(r"\s+", " ", sentence or "").strip()
    out, seen = [], set()
    for r in (meta.search(sel, k=4) if meta is not None else []):
        r = dict(r, passages=r.get("passages") or [])
        if r.get("match") == "title":
            # the selection is (nearly) the paper's title: the text index does not contain titles, so this is often
            # the only way to find it. Rate it on its abstract (or title) like a text hit, not pinned on top.
            ab = None
            if searcher._p is not None:
                row = searcher._p.execute("SELECT abstract FROM papers WHERE key=?", (r["key"],)).fetchone()
                ab = row[0] if row else None
            r["passages"] = [dict(kind="abstract" if ab else "title", text=ab or r.get("title") or "", page=None)]
        out.append(r)
        seen.add(r["key"])
    dense = searcher.index is not None and searcher.status == "ready"
    # the selection alone retrieves best; the whole sentence pulls results back to the sentence topic. Only a one-word
    # selection gets its sentence as a second, lower-priority query.
    queries = [sel] + ([f"{sel}: {sent}"] if len(sel.split()) < 2 and sent and sent != sel else [])
    mode = "unavailable"
    lists = []
    for q in queries:
        res, mode = searcher.search(q, k=k + 4, dense=dense)
        lists.append(res)
    # interleave the result lists (selection first), unique papers
    for i in range(max((len(L) for L in lists), default=0)):
        for L in lists:
            if i < len(L) and L[i]["key"] not in seen:
                seen.add(L[i]["key"])
                out.append(dict(L[i], match="text"))
    out = out[:k + len([r for r in out if r.get("match") in ("key", "author", "title")])]
    judged = False
    statement = sel                     # judging the whole sentence would rate papers for the OTHER parts of it
    if use_judge and dense:
        for r in out[:judge_n]:
            ps = r.get("passages") or []
            if not ps:
                continue
            try:
                pp = [(judge({"thesis_statement": statement, "passage": x["text"][:1500],
                              "paper_title": r.get("title") or ""}), x) for x in ps[:2]]
            except Exception as e:  # noqa: BLE001
                searcher.error = f"judge: {e}"
                break
            p, best = max(pp, key=lambda z: z[0])
            r["p_support"] = round(float(p), 3)
            r["passages"] = [best] + [x for x in ps if x is not best]
            judged = True
        # judged papers by P(support), metadata matches stay on top, the rest keep retrieval order
        top = [r for r in out if r.get("match") in ("key", "author")]
        rest = [r for r in out if r.get("match") not in ("key", "author")]
        rest.sort(key=lambda r: -(r.get("p_support") if r.get("p_support") is not None else -1))
        out = top + rest
    for r in out:
        p = r.get("p_support")
        r["assessment"] = (None if p is None else "likely supports" if p >= 0.8 else "may support" if p >= 0.6
                           else "related" if p >= 0.35 else "weak")
    return {"results": out, "mode": mode, "judged": judged, "statement": statement,
            "ms": int((time.time() - t0) * 1000)}
