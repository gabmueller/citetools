"""BibTeX helpers: keys of the thesis bib, entries from refengine outputs or generated from the pool record,
the staging bib (data/additions.bib) and the (confirmed) append to the thesis references.bib."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from .store import CFG, DATA, REF_DATA, REF_OUT, TZ

# an entry starts at the beginning of a line; '% @article{…' (commented-out blocks, e.g. refengine's
# "already in thesis bib" notes) is not an entry
ENTRY_RE = re.compile(r"^[ \t]*@(\w+)\s*\{\s*([^,\s]+)\s*,", re.MULTILINE)
NEXT_ENTRY_RE = re.compile(r"[ \t]*@\w+\s*\{")
BIBRES_RE = re.compile(r"^[^%\n]*\\(?:addbibresource|bibliography)\s*(?:\[[^\]]*\])?\s*\{([^}]+)\}", re.MULTILINE)


def _entry_end(text: str, i: int) -> int | None:
    """Index after the brace that closes the entry whose opening brace is at i (None when unterminated, i.e. the
    file ends or a new '@type{' line starts before the braces balance)."""
    depth = 0
    j, n = i, len(text)
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        elif c == "\n" and NEXT_ENTRY_RE.match(text, j + 1):
            return None
        j += 1
    return None


def split_entries(text: str) -> dict[str, str]:
    """{key: entry text} for the complete entries of a .bib text (first one wins for duplicate keys)."""
    out = {}
    for m in ENTRY_RE.finditer(text):
        if m.group(1).lower() in ("comment", "string", "preamble"):
            continue
        end = _entry_end(text, text.index("{", m.start()))
        if end is None:
            continue
        out.setdefault(m.group(2), text[m.start():end].strip() + "\n")
    return out


def bib_resources(bib_path: Path) -> list[Path]:
    """All bib files the thesis loads (\\addbibresource / \\bibliography in the .tex files next to bib_path),
    always including bib_path itself first."""
    bib_path = Path(bib_path)
    out = [bib_path]
    for tex in sorted(bib_path.parent.glob("*.tex")):
        try:
            t = tex.read_text(errors="replace")
        except OSError:
            continue
        for m in BIBRES_RE.finditer(t):
            for name in m.group(1).split(","):
                name = name.strip()
                if not name:
                    continue
                q = (bib_path.parent / name)
                if q.suffix != ".bib":
                    q = q.with_name(q.name + ".bib")
                if q.exists() and q.resolve() not in [x.resolve() for x in out]:
                    out.append(q)
    return out


def pool_con() -> sqlite3.Connection | None:
    p = REF_DATA / "refpool.sqlite"
    if not p.exists():
        return None
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    return con


class Bib:
    def __init__(self, bib_path: Path, additions: Path | None = None, backups: Path | None = None):
        self.path = Path(bib_path)
        self.additions = Path(additions or DATA / "additions.bib")
        self.backups = Path(backups or DATA / "backups")
        self._keys: set[str] = set()
        self._entries: dict[str, tuple[str, str]] = {}
        self._mtime = None
        self._lock = threading.Lock()
        self._sources: dict[str, tuple[str, str]] | None = None
        self._pool = pool_con()
        # one sqlite connection shared by the server's request threads: sqlite3 objects are not safe for concurrent
        # use (parallel /api/bib/keys requests failed with "InterfaceError: bad parameter or other API misuse")
        self._pool_lock = threading.RLock()

    def _load(self):
        """Keys and entries of every bib file the thesis loads (references.bib + e.g. own_publications.bib)."""
        with self._lock:
            files = bib_resources(self.path)
            sig = []
            for f in files:
                try:
                    sig.append((str(f), f.stat().st_mtime_ns))
                except FileNotFoundError:
                    pass
            if sig != self._mtime:
                entries: dict[str, tuple[str, str]] = {}
                for f, _ in sig:
                    for k, e in split_entries(Path(f).read_text(errors="replace")).items():
                        entries.setdefault(k, (e, f"thesis {Path(f).name}"))
                self._entries = entries
                self._keys = set(entries)
                self._mtime = sig
            return self._keys, self._entries

    def keys(self) -> set[str]:
        """Keys the thesis can cite: all loaded bib files, not only references.bib."""
        return self._load()[0]

    def has(self, key: str) -> bool:
        return key in self.keys()

    def staged_keys(self) -> set[str]:
        return set(split_entries(self.additions.read_text())) if self.additions.exists() else set()

    def _refengine_entries(self) -> dict[str, tuple[str, str]]:
        if self._sources is None:
            src: dict[str, tuple[str, str]] = {}
            out = REF_OUT
            files = sorted(out.glob("thesis_bib_additions*.bib")) + sorted(out.glob("*candidates.bib")) + \
                sorted(out.glob("*/*candidates.bib"))
            for f in files:
                for k, e in split_entries(f.read_text(errors="replace")).items():
                    src.setdefault(k, (e, f"refengine/out/{f.relative_to(out)}"))
            self._sources = src
        return self._sources

    def paper(self, key: str) -> dict | None:
        if not self._pool:
            return None
        with self._pool_lock:
            r = self._pool.execute("SELECT * FROM papers WHERE key=?", (key,)).fetchone()
            return dict(r) if r else None

    def entry(self, key: str, fallback: dict | None = None) -> tuple[str | None, str]:
        """(bibtex, origin)."""
        hit = self._load()[1].get(key)
        if hit:
            return hit
        if self.additions.exists():
            e = split_entries(self.additions.read_text()).get(key)
            if e:
                return e, "data/additions.bib"
        if fallback and fallback.get("placeholder"):
            # a generated key for a paper outside the pool: never take another paper's record under that name
            return generate(key, fallback), "generated from suggestion (not in pool)"
        src = self._refengine_entries().get(key)
        if src:
            return src
        p = self.paper(key)
        if p:
            return generate(key, p), "generated from pool record"
        if fallback:
            return generate(key, fallback), "generated from suggestion"
        return None, "unknown key"

    def stage(self, key: str, fallback: dict | None = None) -> str:
        if key in self.staged_keys():
            return "already staged"
        if self.has(key):
            return "already in thesis bib"
        e, origin = self.entry(key, fallback)
        if not e or key not in split_entries(e):
            raise KeyError(key)
        self.additions.parent.mkdir(parents=True, exist_ok=True)
        lead = "\n" if self.additions.exists() and self.additions.stat().st_size else ""
        with open(self.additions, "a") as f:
            f.write(lead + f"% staged by citeditor {datetime.now(TZ):%Y-%m-%d %H:%M} ({origin})\n" + e.strip() + "\n")
        return "staged"

    def append_to_thesis(self, key: str, fallback: dict | None = None) -> str:
        """The only write to the thesis bib; the UI asks for confirmation first."""
        if self.has(key):
            return "already in thesis bib"
        e, origin = self.entry(key, fallback)
        if not e or key not in split_entries(e):   # never write an unterminated or foreign entry
            raise KeyError(key)
        old = self.path.read_text()
        self.backups.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
        shutil.copy2(self.path, self.backups / f"{self.path.stem}.{stamp}.bib")
        new = old.rstrip("\n") + "\n\n" + e.strip() + "\n"
        tmp = self.path.with_name("." + self.path.name + ".citeditor.tmp")
        tmp.write_text(new)
        os.replace(tmp, self.path)
        return "appended"


def _bibval(s) -> str:
    return str(s).replace("{", "").replace("}", "").strip()


# journal from the DOI prefix, for records without a venue (keyless idea refs carry only a DOI)
DOI_JOURNALS = [
    ("10.1103/revmodphys.", "Reviews of Modern Physics"), ("10.1103/physrevlett.", "Physical Review Letters"),
    ("10.1103/physreva.", "Physical Review A"), ("10.1103/physrevb.", "Physical Review B"),
    ("10.1103/physrevd.", "Physical Review D"), ("10.1103/physreve.", "Physical Review E"),
    ("10.1103/physrevx.", "Physical Review X"), ("10.1103/physrevapplied.", "Physical Review Applied"),
    ("10.1103/physrevresearch.", "Physical Review Research"), ("10.1103/physrev.", "Physical Review"),
    ("10.1038/nature", "Nature"), ("10.1038/s41586-", "Nature"), ("10.1038/nphys", "Nature Physics"),
    ("10.1038/s41567-", "Nature Physics"), ("10.1038/ncomms", "Nature Communications"),
    ("10.1038/s41467-", "Nature Communications"), ("10.1038/nphoton", "Nature Photonics"),
    ("10.1038/s41566-", "Nature Photonics"), ("10.1038/s41598-", "Scientific Reports"),
    ("10.1038/s41526-", "npj Microgravity"), ("10.1126/science", "Science"), ("10.1126/sciadv", "Science Advances"),
    ("10.1088/0026-1394/", "Metrologia"), ("10.1088/1681-7575/", "Metrologia"),
    ("10.1088/1367-2630/", "New Journal of Physics"), ("10.1088/0264-9381/", "Classical and Quantum Gravity"),
    ("10.1088/1361-6382/", "Classical and Quantum Gravity"), ("10.1093/gji/", "Geophysical Journal International"),
    ("10.1140/epjqt/", "EPJ Quantum Technology"), ("10.1140/epjd/", "The European Physical Journal D"),
    ("10.1007/s00340-", "Applied Physics B"), ("10.1007/s10686-", "Experimental Astronomy"),
    ("10.1063/1.5", "Review of Scientific Instruments"), ("10.1364/ol.", "Optics Letters"),
    ("10.1364/oe.", "Optics Express"), ("10.1016/j.asr.", "Advances in Space Research"),
    ("10.12942/lrr-", "Living Reviews in Relativity"), ("10.1007/lrr-", "Living Reviews in Relativity"),
    ("10.1007/s41114-", "Living Reviews in Relativity"),
]


def journal_from_doi(doi: str | None) -> str:
    d = (doi or "").strip().lower()
    for pre, j in DOI_JOURNALS:
        if d.startswith(pre):
            return j
    return ""


def _authors(raw) -> tuple[list[str], bool]:
    """(author names, truncated): 'First Author et al.' gives (['First Author'], True)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [a.strip() for a in re.split(r";|,| and ", raw) if a.strip()]
    if isinstance(raw, str):
        raw = [raw]
    names, trunc = [], False
    for a in raw or []:
        a = str(a or "").strip()
        if re.search(r"\bet\s*al\b\.?", a):
            trunc = True
            a = re.sub(r"\s*,?\s*\bet\s*al\b\.?", "", a).strip(" ,")
        if a.lower() in ("others", ""):
            trunc = trunc or a.lower() == "others"
            continue
        names.append(_bibval(a))
    return names, trunc


def generate(key: str, p: dict) -> str:
    """BibTeX from a pool record or a suggestion. Truncated author lists end in 'and others'; a missing journal is
    taken from the DOI prefix when known; incomplete entries get a note saying what to check."""
    names, trunc = _authors(p.get("authors"))
    author = " and ".join(names + (["others"] if trunc and names else []))
    journal = _bibval(p.get("venue") or "") or journal_from_doi(p.get("doi"))
    typ = "article" if journal else ("misc" if p.get("arxiv") else "article")
    missing = [w for w, v in (("full author list", not names or trunc), ("journal", not journal and
                                                                          not p.get("arxiv"))) if v]
    fields = [("author", author),
              ("title", "{" + _bibval(p.get("title") or "") + "}"), ("journal", journal),
              ("volume", _bibval(p.get("volume") or "")), ("pages", _bibval(p.get("pages") or "")),
              ("year", str(p.get("year") or "")), ("doi", _bibval(p.get("doi") or ""))]
    if p.get("arxiv"):
        fields += [("eprint", _bibval(p["arxiv"])), ("archivePrefix", "arXiv")]
    if missing:
        fields.append(("note", "citeditor: generated entry, check " + " and ".join(missing)))
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v and v != "{}")
    return f"@{typ}{{{key},\n{body}\n}}\n"


# ---------------------------------------------------------------------------------------------- auto-append on save
CITE_RE = re.compile(r"\\[A-Za-z]*cite[a-z]*\*?\s*(?:\[[^\]]*\]\s*){0,2}\{([^}]*)\}")
BIBCACHE = DATA / "bib_cache"
REF_BIBCACHE = REF_DATA / "cache" / "bibtex"           # refengine s9c_bib.py cache (same file names)
DROP_FIELDS = {"month", "abstract", "copyright", "language", "file", "urldate"}

# characters pdflatex (utf8 inputenc, T1) cannot typeset -> LaTeX; letters with diacritics and typographic quotes
# and dashes are fine and stay
_GREEK = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon " \
         "phi chi psi omega".split()
UNI_TEX = {"\u2212": "-", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u00a0": "~", "\u2009": " ", "\u202f": " ",
           "\u2002": " ", "\u2003": " ", "\u200b": "", "\u00b1": r"$\pm$", "\u2213": r"$\mp$", "\u00d7": r"$\times$",
           "\u2248": r"$\approx$", "\u2264": r"$\leq$", "\u2265": r"$\geq$", "\u223c": r"$\sim$", "\u2192": r"$\to$",
           "\u221e": r"$\infty$", "\u00b5": r"$\mu$", "\u0127": r"$\hbar$", "\u210f": r"$\hbar$", "\u2032": "'",
           # text-mode angle brackets: biber rewrites a math \rangle as \textrangle, which then fails in math mode
           "\u27e8": r"\textlangle{}", "\u27e9": r"\textrangle{}", "\u3008": r"\textlangle{}",
           "\u3009": r"\textrangle{}", "\u2329": r"\textlangle{}", "\u232a": r"\textrangle{}", "\u00b0": r"\textdegree{}", "\u2026": r"\ldots{}",
           "\u2070": r"$^0$", "\u00b9": r"$^1$", "\u00b2": r"$^2$", "\u00b3": r"$^3$", "\u2074": r"$^4$",
           "\u2075": r"$^5$", "\u2076": r"$^6$", "\u2077": r"$^7$", "\u2078": r"$^8$", "\u2079": r"$^9$",
           "\u207a": r"$^+$", "\u207b": r"$^-$", "\u2080": r"$_0$", "\u2081": r"$_1$", "\u2082": r"$_2$",
           "\u2083": r"$_3$", "\u2084": r"$_4$"}
for _i, _n in enumerate(_GREEK):
    UNI_TEX.setdefault(chr(0x3B1 + _i + (1 if _i >= 17 else 0)), f"$\\{_n}$")          # α … ω (skip final sigma)
    if _n not in ("omicron",):
        UNI_TEX.setdefault(chr(0x391 + _i + (1 if _i >= 17 else 0)),
                           f"$\\{_n.capitalize()}$" if _n in ("gamma", "delta", "theta", "lambda", "xi", "pi", "sigma",
                                                              "upsilon", "phi", "psi", "omega") else _n[0].upper())
UNI_TEX["\u03c2"] = r"$\varsigma$"
UNI_TEX.update({"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl"})   # PDF ligatures
UNI_TEX["\u03bf"] = "o"


def _ok_char(c: str) -> bool:
    o = ord(c)
    return o < 0x80 or 0xC0 <= o <= 0x17F or c in "\u2018\u2019\u201c\u201d\u2013\u2014\u00e9\u00a7\u00df"


def latex_safe(entry: str) -> tuple[str, list[str]]:
    """Replace characters that break pdflatex; returns (entry, removed unknown characters). url/doi stay untouched."""
    removed: list[str] = []

    def fix(s: str) -> str:
        out = []
        for c in s:
            if _ok_char(c):
                out.append(c)
            elif c in UNI_TEX:
                out.append(UNI_TEX[c])
            else:
                removed.append(c)
        return re.sub(r"\$\$", "", "".join(out))                       # $\pm$$\mu$ -> $\pm\mu$

    parts = re.split(r"(\b(?:url|doi)\s*=\s*\{[^}]*\})", entry, flags=re.I)
    return "".join(p if i % 2 else fix(p) for i, p in enumerate(parts)), removed


def cited_keys(tex: str) -> list[str]:
    """All keys of \\cite-like commands outside comments, in order of first use."""
    keys: list[str] = []
    for line in tex.splitlines():
        line = re.sub(r"(?<!\\)%.*", "", line)
        for m in CITE_RE.finditer(line):
            for k in m.group(1).split(","):
                k = k.strip()
                if k and k not in keys:
                    keys.append(k)
    return keys


def _fields(entry: str) -> tuple[str, str, list[tuple[str, str]]]:
    """(type, key, [(name, value without outer braces/quotes)]) of one BibTeX entry, brace-aware."""
    m = re.match(r"\s*@(\w+)\s*\{\s*([^,\s]+)\s*,", entry)
    if not m:
        raise ValueError("not a bibtex entry")
    typ, key, i, out = m.group(1), m.group(2), m.end(), []
    while True:
        f = re.compile(r"\s*([A-Za-z][\w\-]*)\s*=\s*").match(entry, i)
        if not f:
            break
        name, j = f.group(1), f.end()
        if j < len(entry) and entry[j] == "{":
            depth, k = 0, j
            while k < len(entry):
                depth += {"{": 1, "}": -1}.get(entry[k], 0)
                if depth == 0:
                    break
                k += 1
            val, i = entry[j + 1:k], k + 1
        elif j < len(entry) and entry[j] == "\"":
            k = entry.index("\"", j + 1)
            val, i = entry[j + 1:k], k + 1
        else:
            v = re.compile(r"[^,}\s]+").match(entry, j)
            val, i = (v.group(0) if v else ""), (v.end() if v else j)
        out.append((name.lower(), val.strip()))
        c = re.compile(r"\s*,?").match(entry, i)
        i = c.end()
    return typ.lower(), key, out


ORDER = ["author", "title", "journal", "booktitle", "editor", "school", "volume", "number", "pages", "year",
         "publisher", "eprint", "archiveprefix", "doi", "url", "note", "keywords"]


def format_entry(typ: str, key: str, fields: list[tuple[str, str]]) -> str:
    d = {}
    for n, v in fields:
        if n not in DROP_FIELDS and v and n not in d:
            d[n] = re.sub(r"\s+", " ", v)
    names = sorted(d, key=lambda n: (ORDER.index(n) if n in ORDER else len(ORDER), n))
    body = ",\n".join(f"  {n} = {{{d[n]}}}" for n in names)
    return f"@{typ}{{{key},\n{body}\n}}\n"


def fetch_doi_bibtex(doi: str, timeout: float = 8.0) -> str | None:
    """Publisher BibTeX via doi.org content negotiation; cached (also reads refengine's s9c_bib cache)."""
    doi = (doi or "").strip().lower()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)
    if not doi.startswith("10."):
        return None
    name = re.sub(r"[^a-z0-9]+", "_", doi) + ".bib"
    for d in (BIBCACHE, REF_BIBCACHE):
        f = d / name
        if f.exists() and f.read_text().lstrip().startswith("@"):
            return f.read_text()
    try:
        import httpx
        r = httpx.get(f"https://doi.org/{doi}", headers={"Accept": "application/x-bibtex; charset=utf-8",
                                                        "User-Agent": CFG.get("citeditor.user_agent")},
                      follow_redirects=True, timeout=timeout)
    except Exception:  # noqa: BLE001  (offline, no httpx)
        return None
    if r.status_code != 200 or not r.text.lstrip().startswith("@"):
        return None
    BIBCACHE.mkdir(parents=True, exist_ok=True)
    (BIBCACHE / name).write_text(r.text)
    return r.text


def _bib_lookup(self: "Bib", k: str, fb: dict | None, online: bool) -> tuple[str | None, str]:
    """Best entry for key k: staged additions.bib, refengine publisher entries, doi.org, generated from the pool."""
    if self.additions.exists():
        e = split_entries(self.additions.read_text()).get(k)
        if e:
            return e, "data/additions.bib"
    src = self._refengine_entries().get(k)
    if src:
        return src
    if online:
        rec = self.paper(k) or fb or {}
        if rec.get("doi") and not (fb or {}).get("placeholder"):
            raw = fetch_doi_bibtex(rec.get("doi"))
            if raw:
                return raw, f"doi.org ({rec['doi']})"
    e, origin = self.entry(k, fb)
    if e is None or origin == "unknown key" or origin.startswith("thesis "):
        return None, ""
    return e, origin


def _bib_add_missing(self: "Bib", keys: list[str], fallback=None, online: bool = True, resolve=None) -> dict:
    """Append entries for every key not in any thesis bib file (one backup, one atomic write). Sources in order:
    staged additions.bib, refengine publisher entries, doi.org (DOI from pool/suggestion), generated from pool record.
    A key unknown under its own name (e.g. dAubrac2024 for the pool's DeValmont2024) is matched with resolve(key)
    -> pool key (one clear author+year match) and written under the author's key.
    If that paper is already in the bib under its own key, nothing is added and same_as names it.
    Returns {"added": [{key, origin}], "missing": [keys without any source], "removed_chars": {key: chars},
    "same_as": {cited key: key already in the bib}}."""
    have = self.keys()
    todo = [k for k in keys if k not in have]
    added, missing, removed, blocks, same_as = [], [], {}, [], {}
    for k in todo:
        fb = fallback(k) if fallback else None
        e, origin = _bib_lookup(self, k, fb, online)
        pdf_key = k
        if not e and resolve:
            k2 = resolve(k)
            if k2 and k2 != k and k2 in have:
                same_as[k] = k2          # the paper is already in the bib under another key: no second entry
                continue
            if k2 and k2 != k:
                pdf_key = k2
                e, origin = _bib_lookup(self, k2, fallback(k2) if fallback else None, online)
                origin = f"matched pool paper {k2}; {origin}" if e else ""
        if not e:
            missing.append(k)
            continue
        try:
            typ, _old, fields = _fields(e)
        except ValueError:
            missing.append(k)
            continue
        # publisher keywords are noise; 'nopdf' marks entries written without the paper at hand
        # (convention of references/bib_without_pdf.md)
        nopdf = "nopdf" in dict(fields).get("keywords", "") or not (PDF_DIR / f"{pdf_key}.pdf").exists()
        fields = [(n, v) for n, v in fields if n != "keywords"] + ([("keywords", "nopdf")] if nopdf else [])
        text, rm = latex_safe(format_entry(typ, k, fields))
        if rm:
            removed[k] = "".join(sorted(set(rm)))
        blocks.append(f"% added by citeditor on save {datetime.now(TZ):%Y-%m-%d %H:%M} ({origin})\n" + text.strip())
        added.append({"key": k, "origin": origin})
    _append_blocks(self, blocks)
    return {"added": added, "missing": missing, "removed_chars": removed, "same_as": same_as}


def _append_blocks(self: "Bib", blocks: list[str]):
    """Append BibTeX blocks to the thesis references.bib: one backup, one atomic write."""
    if not blocks:
        return
    old = self.path.read_text()
    self.backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    shutil.copy2(self.path, self.backups / f"{self.path.stem}.{stamp}.bib")
    tmp = self.path.with_name("." + self.path.name + ".citeditor.tmp")
    tmp.write_text(old.rstrip("\n") + "\n\n" + "\n\n".join(blocks) + "\n")
    os.replace(tmp, self.path)


# ---------------------------------------------------------------------------------------------- pasted BibTeX
PASTE_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:+\-]{0,79}$")


def _norm_title(s: str) -> str:
    from .metasearch import norm   # LaTeX/umlaut-aware lower-case ASCII
    return re.sub(r"[^a-z0-9]+", " ", norm(s or "")).strip()


def _doi_of(v: str) -> str:
    return re.sub(r"^https?://(dx\.)?doi\.org/", "", (v or "").strip().lower())


def _surname_key(author: str) -> str:
    """'Lindqvist, M' -> 'Lindqvist'; 'Elodie d'Aubrac de Valmont' -> 'DAubracDeValmont'; first author only."""
    from .metasearch import norm
    first = re.split(r"\s+and\s+", (author or "").strip())[0].strip()
    sur = first.split(",", 1)[0] if "," in first else (first.split()[-1] if first.split() else "")
    parts = [w for w in re.split(r"[^a-z]+", norm(sur)) if w]
    return "".join(w[:1].upper() + w[1:] for w in parts) or "Anon"


def _bib_index(self: "Bib") -> tuple[dict, dict]:
    """(DOI -> key, normalised title -> key) of the thesis bib files."""
    dois, titles = {}, {}
    for k, (e, _src) in self._load()[1].items():
        try:
            _typ, _k, fields = _fields(e)
        except ValueError:
            continue
        d = dict(fields)
        if d.get("doi"):
            dois.setdefault(_doi_of(d["doi"]), k)
        if d.get("title"):
            titles.setdefault(_norm_title(d["title"]), k)
    return dois, titles


def _bib_paste_preview(self: "Bib", text: str) -> list[dict]:
    """Parse pasted BibTeX (one or more entries) and propose for each: the key (the pool's key when DOI or title match
    a pool paper, else FirstAuthorYear with a/b/... if taken), the paper already in the bib (duplicate_of), the
    cleaned entry as it would be written."""
    entries = split_entries(text)
    if not entries and text.strip().startswith("@"):
        entries = {"?": text.strip()}
    dois, titles = _bib_index(self)
    have = self.keys()
    out = []
    for orig, e in entries.items():
        try:
            typ, okey, fields = _fields(e)
        except ValueError as ex:
            out.append({"orig_key": orig, "error": f"cannot parse: {ex}"})
            continue
        d = dict(fields)
        doi, ntitle = _doi_of(d.get("doi", "")), _norm_title(d.get("title", ""))
        year = (d.get("year") or d.get("date") or "")[:4]
        dup = dois.get(doi) if doi else None
        dup = dup or (titles.get(ntitle) if ntitle else None)
        pool_key, pool_pdf = None, False
        if self._pool is not None:
            row = None
            if doi:
                with self._pool_lock:
                    row = self._pool.execute("SELECT key, pdf_status, doi FROM papers WHERE lower(doi)=?",
                                             (doi,)).fetchone()
            if row is None and ntitle:
                with self._pool_lock:
                    rows = self._pool.execute("SELECT key, title, pdf_status, doi FROM papers WHERE year=? OR ?=''",
                                              (int(year) if year.isdigit() else -1, year)).fetchall()
                for r in rows:
                    if _norm_title(r["title"]) == ntitle:
                        row = r
                        break
            if row is not None:
                pool_key, pool_pdf = row["key"], row["pdf_status"] == "ok"
                if not doi and row["doi"]:                 # complete the pasted entry with the pool's DOI
                    doi = _doi_of(row["doi"])
                    fields = fields + [("doi", row["doi"])]
                    dup = dup or dois.get(doi)
        if dup:
            key = dup
        elif pool_key and pool_key not in have:
            key = pool_key
        else:
            base = _surname_key(d.get("author", "")) + (year if year.isdigit() else "")
            key, n = base, 0
            def pool_taken(k):
                if self._pool is None or k == pool_key:
                    return False
                with self._pool_lock:
                    return self._pool.execute("SELECT 1 FROM papers WHERE key=?", (k,)).fetchone() is not None
            while key in have or pool_taken(key):
                key = base + "abcdefghijklmnopqrstuvwxyz"[n]
                n += 1
        text_out, removed = latex_safe(format_entry(typ, key, fields))
        out.append({"orig_key": okey, "key": key, "type": typ, "title": d.get("title", ""), "year": year,
                    "doi": doi or None, "duplicate_of": dup, "pool_key": pool_key, "pool_pdf": pool_pdf,
                    "entry": text_out, "removed_chars": "".join(sorted(set(removed)))})
    return out


def _bib_add_pasted(self: "Bib", items: list[dict]) -> dict:
    """Append pasted entries under the chosen keys (items: {key, entry}); refuses keys already in the bib."""
    have = self.keys()
    added, refused, blocks = [], [], []
    for it in items:
        key = (it.get("key") or "").strip()
        if not PASTE_KEY_RE.match(key):
            refused.append({"key": key, "reason": "invalid key"})
            continue
        if key in have or key in added:
            refused.append({"key": key, "reason": "already in the bib"})
            continue
        try:
            typ, _k, fields = _fields(it.get("entry") or "")
        except ValueError:
            refused.append({"key": key, "reason": "cannot parse the entry"})
            continue
        pdf_key = it.get("pool_key") or key
        fields = [(n, v) for n, v in fields if n != "keywords"] + \
                 ([] if (PDF_DIR / f"{pdf_key}.pdf").exists() else [("keywords", "nopdf")])
        text, _rm = latex_safe(format_entry(typ, key, fields))
        blocks.append(f"% added by citeditor (pasted) {datetime.now(TZ):%Y-%m-%d %H:%M}\n" + text.strip())
        added.append(key)
    _append_blocks(self, blocks)
    return {"added": added, "refused": refused}


PDF_DIR = REF_DATA / "pdf"
Bib.add_missing = _bib_add_missing
Bib.paste_preview = _bib_paste_preview
Bib.add_pasted = _bib_add_pasted      # defined here, next to its helpers
