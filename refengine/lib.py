"""Core library of the reference engine: database, cached HTTP, OpenAlex / Semantic Scholar
clients, deduplication and citation keys.

All state lives in data/refpool.sqlite (single source of truth). HTTP responses are cached in
data/cache/http.sqlite so every stage can be re-run cheaply and resumed after interruptions.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import unicodedata
from pathlib import Path

import httpx
from dotenv import load_dotenv
from rapidfuzz import fuzz

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
from citetools_config import CFG, setup_timezone  # noqa: E402  (repo root: shared config for both tools)

setup_timezone()  # thesis.timezone in the config, e.g. when the machine clock is in another zone
DATA = Path(os.environ.get("REFENGINE_DATA", CFG.refengine_data))
PDF_DIR = DATA / "pdf"
TEXT_DIR = DATA / "text"
OUT = Path(os.environ.get("REFENGINE_OUT", CFG.refengine_out))
_thesis = os.environ.get("THESIS_DIR") or CFG.thesis
THESIS = Path(_thesis) if _thesis else None
TOPICS = CFG.topics
for envf in CFG.env_files:
    if envf.exists():
        load_dotenv(envf)

S2_KEY = os.environ.get("SEMANTIC_SCHOLAR_API_KEY", "").strip().strip('"').strip("'")
CONTACT = os.environ.get("CONTACT_EMAIL", "").strip()
FIELD = CFG.get("thesis.field") or "physics"  # used in local-model prompts ("a physics paper")
# chapter being worked on: REFENGINE_CHAPTER=2 uv run python s7_match.py ...  (chapters come from the config)
CHAPTERS = {n: (c.file, c.title) for n, c in CFG.chapters.items()}
CH = int(os.environ.get("REFENGINE_CHAPTER", str(CFG.get("refengine.default_chapter") or 1)))
CHAPTERS_DIR = (THESIS / CFG.get("paths.chapters_dir")) if THESIS else None
CH_TEX = (CHAPTERS_DIR / CHAPTERS[CH][0]) if CHAPTERS_DIR and CH in CHAPTERS else None
CH_TITLE = CHAPTERS[CH][1] if CH in CHAPTERS else ""
PREFIX = f"ch{CH}"
BIB = (THESIS / CFG.get("paths.bib")) if THESIS else None
OWN_BIB = (THESIS / CFG.get("paths.own_bib")) if THESIS and CFG.get("paths.own_bib") else None
OPENALEX_KEY = os.environ.get("OPENALEX_API_KEY", "").strip().strip('"').strip("'")  # optional, set in the .env file
UA = CFG.get("refengine.user_agent")


def chapter_tex():
    """Path of the current chapter's .tex file; exits with a hint when the config does not name it."""
    if CH_TEX is None:
        raise SystemExit(f"chapter {CH}: set paths.thesis and [chapters.{CH}] in the citetools config "
                         f"({CFG.file or 'citetools.toml not found'})")
    return CH_TEX


def bib_keys_text() -> str:
    """Text of the thesis bib and the own-papers bib (if configured), for key lookups."""
    return "\n".join(p.read_text() for p in (BIB, OWN_BIB) if p and p.exists())


# --------------------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
  id INTEGER PRIMARY KEY,
  key TEXT UNIQUE,              -- citation key, also PDF file name (Doe2018a.pdf)
  doi TEXT, arxiv TEXT, openalex TEXT, s2 TEXT,
  title TEXT, norm_title TEXT, year INTEGER,
  authors TEXT,                 -- json list of display names
  venue TEXT, volume TEXT, pages TEXT,
  type TEXT, is_review INTEGER DEFAULT 0,
  abstract TEXT,
  cited_by_count INTEGER,
  n_refs INTEGER,
  oa_pdf_url TEXT,
  tier INTEGER,                 -- 0 = seed, 1 = expansion
  relevance REAL,
  selected INTEGER DEFAULT 0,   -- 1 = in the working pool (downloaded / processed)
  pdf_status TEXT,              -- ok | manual | failed | NULL
  pdf_source TEXT,
  refs_done INTEGER DEFAULT 0, cites_done INTEGER DEFAULT 0,
  added TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_doi ON papers(doi);
CREATE INDEX IF NOT EXISTS ix_arxiv ON papers(arxiv);
CREATE INDEX IF NOT EXISTS ix_oa ON papers(openalex);
CREATE INDEX IF NOT EXISTS ix_s2 ON papers(s2);
CREATE INDEX IF NOT EXISTS ix_nt ON papers(norm_title);
CREATE TABLE IF NOT EXISTS origins (paper_id INTEGER, origin TEXT, PRIMARY KEY (paper_id, origin));
CREATE TABLE IF NOT EXISTS edges (citing INTEGER, cited INTEGER, PRIMARY KEY (citing, cited));
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def tdb() -> sqlite3.Connection:
    """Separate database for sentences / claims / index, so text stages don't lock the paper pool."""
    con = sqlite3.connect(DATA / "text.sqlite", timeout=120)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def db() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DATA / "refpool.sqlite", timeout=120)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


# --------------------------------------------------------------------------- normalisation
def norm_doi(d: str | None) -> str | None:
    if not d:
        return None
    d = d.strip().lower()
    d = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", d)
    d = d.removeprefix("doi:")
    return d or None


def norm_arxiv(a: str | None) -> str | None:
    if not a:
        return None
    a = a.strip()
    a = re.sub(r"^(https?://)?(www\.)?(export\.)?arxiv\.org/(abs|pdf)/", "", a, flags=re.I)
    a = re.sub(r"^arxiv:", "", a, flags=re.I)
    a = re.sub(r"v\d+$", "", a.removesuffix(".pdf"))
    return a or None


def norm_title(t: str | None) -> str:
    if not t:
        return ""
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"<[^>]+>|\$[^$]*\$|\\[a-z]+", " ", t.lower())
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def ascii_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^A-Za-z]", "", s)


def surname(display_name: str) -> str:
    n = display_name.strip()
    if "," in n:
        return n.split(",")[0].strip()
    parts = n.split()
    if not parts:
        return "Anon"
    i = len(parts) - 1
    while i > 0 and parts[i - 1].lower() in {"van", "von", "de", "der", "den", "di", "da", "le", "la", "du", "dos"}:
        i -= 1
    return "".join(p[:1].upper() + p[1:] for p in parts[i:])


# --------------------------------------------------------------------------- HTTP with cache
class Http:
    def __init__(self, min_interval: float = 0.0):
        (DATA / "cache").mkdir(parents=True, exist_ok=True)
        self.cache = sqlite3.connect(DATA / "cache" / "http.sqlite", timeout=60, check_same_thread=False)
        self.cache.execute("CREATE TABLE IF NOT EXISTS c (h TEXT PRIMARY KEY, url TEXT, status INTEGER, body TEXT, t REAL)")
        self.cache.execute("PRAGMA journal_mode=WAL")
        self.client = httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": UA})
        self.min_interval = min_interval
        self._last = 0.0
        self._lock = threading.Lock()

    def get_json(self, url: str, params: dict | None = None, headers: dict | None = None,
                 retries: int = 6, cache: bool = True, ok_status=(200,)):
        full = str(httpx.URL(url, params=params or {}))
        # cache key without credentials / contact params (so keys never matter for caching)
        pub = {k: v for k, v in (params or {}).items() if k not in ("api_key", "mailto", "email")}
        h = hashlib.sha1(str(httpx.URL(url, params=pub)).encode()).hexdigest()
        if (params or {}).get("mailto") and not (params or {}).get("api_key"):
            h_old = hashlib.sha1(full.encode()).hexdigest()  # entries cached before this change
            if cache:
                with self._lock:
                    row = self.cache.execute("SELECT status, body FROM c WHERE h=?", (h_old,)).fetchone()
                if row:
                    return row[0], json.loads(row[1]) if row[1] else None
        if cache:
            with self._lock:
                row = self.cache.execute("SELECT status, body FROM c WHERE h=?", (h,)).fetchone()
            if row:
                return row[0], json.loads(row[1]) if row[1] else None
        delay, st = 2.0, -1
        for attempt in range(retries):
            with self._lock:
                wait = self.min_interval - (time.time() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.time()
            try:
                r = self.client.get(full, headers=headers or {})
            except httpx.HTTPError:
                time.sleep(delay); delay *= 2; continue
            st = r.status_code
            if st == 429 and float(r.headers.get("retry-after", "0") or 0) > 120:
                return 429, None  # daily budget exhausted (OpenAlex) -> caller falls back
            if st in (429, 500, 502, 503, 504):
                time.sleep(delay); delay = min(delay * 2, 120); continue
            try:
                body = r.json() if st in ok_status else None
            except ValueError:
                body = None
            if cache and st in (200, 404):
                with self._lock:
                    self.cache.execute("INSERT OR REPLACE INTO c VALUES (?,?,?,?,?)",
                                       (h, str(httpx.URL(url, params=pub)), st, json.dumps(body) if body is not None else "", time.time()))
                    self.cache.commit()
            return st, body
        return st, None


# --------------------------------------------------------------------------- OpenAlex
OA_FIELDS = ("id,doi,title,publication_year,authorships,primary_location,type,referenced_works,"
             "cited_by_count,abstract_inverted_index,best_oa_location,locations,ids,biblio")


class OpenAlex:
    base = "https://api.openalex.org"

    def __init__(self, http: Http):
        self.http = http

    def _p(self, extra: dict) -> dict:
        p = dict(extra)
        if OPENALEX_KEY:
            p["api_key"] = OPENALEX_KEY
        elif CONTACT:
            p["mailto"] = CONTACT
        return p

    def work(self, ident: str):
        """ident: 'W123', 'doi:10.x/y' or full openalex url"""
        ident = ident.replace("https://openalex.org/", "")
        st, js = self.http.get_json(f"{self.base}/works/{ident}", self._p({"select": OA_FIELDS}))
        return js if st == 200 else None

    def works_filter(self, filt: str, search: str | None = None, per_page: int = 200, max_items: int = 10_000,
                     sort: str | None = None):
        cursor, out = "*", []
        while cursor and len(out) < max_items:
            p = {"filter": filt, "per-page": per_page, "cursor": cursor, "select": OA_FIELDS}
            if search:
                p["search"] = search
            if sort:
                p["sort"] = sort
            st, js = self.http.get_json(f"{self.base}/works", self._p(p))
            if st != 200 or not js:
                break
            out += js.get("results", [])
            cursor = js.get("meta", {}).get("next_cursor")
            if not js.get("results"):
                break
        return out[:max_items]

    def count(self, filt: str) -> int:
        st, js = self.http.get_json(f"{self.base}/works", self._p({"filter": filt, "per-page": 1, "select": "id"}))
        return (js or {}).get("meta", {}).get("count", 0) if st == 200 else 0

    def works_by_ids(self, ids: list[str]):
        out = []
        ids = [i.replace("https://openalex.org/", "") for i in ids]
        for i in range(0, len(ids), 50):
            chunk = ids[i:i + 50]
            out += self.works_filter("openalex_id:" + "|".join(chunk), per_page=50, max_items=50)
        return out

    def search(self, query: str, n: int = 50, filt: str | None = None):
        p = {"search": query, "per-page": min(n, 200), "select": OA_FIELDS}
        if filt:
            p["filter"] = filt
        st, js = self.http.get_json(f"{self.base}/works", self._p(p))
        return js.get("results", []) if st == 200 and js else []


def oa_abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = [(i, w) for w, idxs in inv.items() for i in idxs]
    return " ".join(w for _, w in sorted(pos))


def oa_to_record(w: dict) -> dict:
    """Convert an OpenAlex work to our paper record."""
    arxiv = None
    for loc in (w.get("locations") or []):
        for u in (loc.get("landing_page_url"), loc.get("pdf_url")):
            if u and "arxiv.org" in u:
                arxiv = norm_arxiv(u)
                break
        if arxiv:
            break
    doi = norm_doi(w.get("doi"))
    if doi and doi.startswith("10.48550/arxiv."):
        arxiv = arxiv or doi.split("arxiv.", 1)[1]
    pl = w.get("primary_location") or {}
    venue = ((pl.get("source") or {}).get("display_name")) or ""
    oa = w.get("best_oa_location") or {}
    bib = w.get("biblio") or {}
    authors = [((a.get("author") or {}).get("display_name") or "") for a in (w.get("authorships") or [])]
    pages = bib.get("first_page") or ""
    if bib.get("last_page") and bib.get("last_page") != pages:
        pages = f"{pages}--{bib['last_page']}"
    typ = w.get("type") or ""
    return dict(
        doi=doi, arxiv=arxiv, openalex=(w.get("id") or "").replace("https://openalex.org/", "") or None,
        title=w.get("title") or "", year=w.get("publication_year"), authors=authors, venue=venue,
        volume=bib.get("volume") or "", pages=pages, type=typ, is_review=int(typ == "review"),
        abstract=oa_abstract(w.get("abstract_inverted_index")), cited_by_count=w.get("cited_by_count"),
        n_refs=len(w.get("referenced_works") or []), oa_pdf_url=oa.get("pdf_url"),
        referenced_works=[r.replace("https://openalex.org/", "") for r in (w.get("referenced_works") or [])],
    )


# --------------------------------------------------------------------------- Semantic Scholar
class S2:
    base = "https://api.semanticscholar.org/graph/v1"
    fields = "title,year,authors,externalIds,venue,publicationTypes,abstract,citationCount,openAccessPdf,journal"

    def __init__(self, http: Http):
        self.http = http
        self.use_key = bool(S2_KEY)

    def _get(self, path, params):
        st, js = -1, None
        for _ in range(2):
            hdr = {"x-api-key": S2_KEY} if self.use_key else {}
            st, js = self.http.get_json(self.base + path, params, headers=hdr)
            if st == 403 and self.use_key:
                self.use_key = False  # key rejected -> public pool
                continue
            break
        return st, js

    def paper(self, ident: str):
        st, js = self._get(f"/paper/{ident}", {"fields": self.fields})
        return js if st == 200 else None

    def batch(self, ids: list[str]):
        """POST /paper/batch (<=500 ids); returns list aligned with ids (None where unknown)."""
        out = []
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            for attempt in range(8):
                hdr = {"x-api-key": S2_KEY} if self.use_key else {}
                try:
                    r = self.http.client.post(self.base + "/paper/batch", params={"fields": self.fields},
                                              json={"ids": chunk}, headers=hdr)
                except httpx.HTTPError:
                    time.sleep(5); continue
                if r.status_code == 403 and self.use_key:
                    self.use_key = False; continue
                if r.status_code in (429, 500, 502, 503, 504):
                    time.sleep(min(5 * 2 ** attempt, 120)); continue
                out += r.json() if r.status_code == 200 else [None] * len(chunk)
                break
            else:
                out += [None] * len(chunk)
            time.sleep(1.1)
        return out

    def citations(self, ident: str, max_items: int = 2000):
        out, offset = [], 0
        while offset < max_items:
            st, js = self._get(f"/paper/{ident}/citations", {"fields": self.fields, "limit": 1000, "offset": offset})
            if st != 200 or not js:
                break
            out += [d["citingPaper"] for d in js.get("data", []) if d.get("citingPaper", {}).get("paperId")]
            if js.get("next") is None:
                break
            offset = js["next"]
        return out

    def search(self, query: str, limit: int = 20):
        st, js = self._get("/paper/search", {"query": query, "limit": limit, "fields": self.fields})
        return (js or {}).get("data", []) if st == 200 else []

    def match(self, title: str):
        st, js = self._get("/paper/search/match", {"query": title, "fields": self.fields})
        d = (js or {}).get("data") if st == 200 else None
        return d[0] if d else None

    def references(self, ident: str, limit: int = 1000):
        st, js = self._get(f"/paper/{ident}/references", {"fields": self.fields, "limit": limit})
        return [d["citedPaper"] for d in (js or {}).get("data", []) if d.get("citedPaper")] if st == 200 else []


def s2_to_record(p: dict) -> dict:
    ext = p.get("externalIds") or {}
    types = p.get("publicationTypes") or []
    return dict(doi=norm_doi(ext.get("DOI")), arxiv=norm_arxiv(ext.get("ArXiv")), s2=p.get("paperId"),
                title=p.get("title") or "", year=p.get("year"),
                authors=[a.get("name", "") for a in (p.get("authors") or [])], venue=(p.get("journal") or {}).get("name") or p.get("venue") or "",
                type=",".join(types).lower(), is_review=int("Review" in types), abstract=p.get("abstract") or "",
                cited_by_count=p.get("citationCount"), volume=(p.get("journal") or {}).get("volume") or "",
                pages=((p.get("journal") or {}).get("pages") or "").strip(),
                oa_pdf_url=(p.get("openAccessPdf") or {}).get("url") or None)


# --------------------------------------------------------------------------- dedup + upsert
def find_existing(con, rec: dict):
    for col in ("doi", "arxiv", "openalex", "s2"):
        v = rec.get(col)
        if v:
            row = con.execute(f"SELECT * FROM papers WHERE {col}=?", (v,)).fetchone()
            if row:
                return row
    nt = norm_title(rec.get("title"))
    if len(nt) > 20:
        rows = con.execute("SELECT * FROM papers WHERE substr(norm_title,1,12)=?", (nt[:12],)).fetchall()
        for row in rows:
            if fuzz.ratio(nt, row["norm_title"]) >= 95:
                y1, y2 = rec.get("year"), row["year"]
                if not y1 or not y2 or abs(y1 - y2) <= 2:
                    return row
    return None


def make_key(con, authors: list[str], year) -> str:
    base = ascii_name(surname(authors[0])) if authors else "Anon"
    base = (base[:1].upper() + base[1:]) or "Anon"
    base = f"{base}{year or 'ND'}"
    if not con.execute("SELECT 1 FROM papers WHERE key=?", (base,)).fetchone():
        return base
    for suf in "abcdefghijklmnopqrstuvwxyz":
        k = base + suf
        if not con.execute("SELECT 1 FROM papers WHERE key=?", (k,)).fetchone():
            return k
    return base + hashlib.sha1(str(time.time()).encode()).hexdigest()[:4]


MERGE_COLS = ("doi", "arxiv", "openalex", "s2", "title", "year", "venue", "volume", "pages", "type", "abstract",
              "cited_by_count", "n_refs", "oa_pdf_url")


def upsert(con, rec: dict, origin: str | None = None, tier: int | None = None, key: str | None = None) -> int:
    """Insert or merge a paper record; returns the paper id."""
    row = find_existing(con, rec)
    if row is None:
        k = key if key and not con.execute("SELECT 1 FROM papers WHERE key=?", (key,)).fetchone() else make_key(
            con, rec.get("authors") or [], rec.get("year"))
        cur = con.execute(
            "INSERT INTO papers (key,doi,arxiv,openalex,s2,title,norm_title,year,authors,venue,volume,pages,type,"
            "is_review,abstract,cited_by_count,n_refs,oa_pdf_url,tier) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (k, rec.get("doi"), rec.get("arxiv"), rec.get("openalex"), rec.get("s2"), rec.get("title"),
             norm_title(rec.get("title")), rec.get("year"), json.dumps(rec.get("authors") or [], ensure_ascii=False),
             rec.get("venue"), rec.get("volume"), rec.get("pages"), rec.get("type"), rec.get("is_review", 0),
             rec.get("abstract"), rec.get("cited_by_count"), rec.get("n_refs"), rec.get("oa_pdf_url"),
             tier if tier is not None else 1))
        pid = cur.lastrowid
    else:
        pid = row["id"]
        upd = {}
        for c in MERGE_COLS:
            v = rec.get(c)
            if v and not row[c]:
                upd[c] = v
        if rec.get("doi") and row["doi"] and row["doi"].startswith("10.48550") and not rec["doi"].startswith("10.48550"):
            upd["doi"] = rec["doi"]
        if rec.get("is_review") and not row["is_review"]:
            upd["is_review"] = 1
        if rec.get("authors") and row["authors"] in (None, "[]"):
            upd["authors"] = json.dumps(rec["authors"], ensure_ascii=False)
        if tier is not None and (row["tier"] is None or tier < row["tier"]):
            upd["tier"] = tier
        if upd:
            con.execute(f"UPDATE papers SET {','.join(k + '=?' for k in upd)} WHERE id=?", (*upd.values(), pid))
    if origin:
        con.execute("INSERT OR IGNORE INTO origins VALUES (?,?)", (pid, origin))
    return pid


def log(msg: str, name: str = "pipeline"):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    (DATA / "logs").mkdir(parents=True, exist_ok=True)
    with open(DATA / "logs" / f"{name}.log", "a") as f:
        f.write(line + "\n")
