"""Search by citation key, author surname, year (and title words) over the refengine pool and every bib file the thesis
loads. Works without the text index (e.g. on a machine that only has the git state).

A paper matches when every query word matches its key, an author name or a title word, at least one word matches
the key or an author, and a 4-digit year in the query (if any) equals its year. Ranking: exact key, key prefix, then
the number of author/key hits.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import unicodedata

from .bib import Bib

YEAR_RE = re.compile(r"^(1[89]\d\d|20\d\d)[a-z]?$")
FIELD_RE = re.compile(r"\b(author|title|year|date|doi|eprint|journaltitle|journal)\s*=\s*", re.I)


def norm(s: str) -> str:
    """lower-case ASCII: Gr{\\"u}nwald -> grunwald, Bord\\'e -> borde, Grünwald -> grunwald."""
    s = re.sub(r"\\[a-zA-Z]+\s*(?=\{)", "", s or "")      # \textit{…} -> {…}
    s = re.sub(r"\\[\"'`^~=.uvHckrb]\s*", "", s)           # accent commands
    s = unicodedata.normalize("NFKD", s.replace("ß", "ss")).encode("ascii", "ignore").decode()
    return re.sub(r"[{}\\]", "", s).lower()


def words(s: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", norm(s)) if w]


def _field(entry: str, name: str) -> str:
    for m in FIELD_RE.finditer(entry):
        if m.group(1).lower() != name:
            continue
        i = m.end()
        if i < len(entry) and entry[i] in "{\"":
            close, depth, j = ("}" if entry[i] == "{" else "\""), 0, i
            while j < len(entry):
                c = entry[j]
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if close == "}" and depth == 0:
                        return entry[i + 1:j]
                elif c == "\"" and close == "\"" and j > i and depth == 0:
                    return entry[i + 1:j]
                j += 1
            return entry[i + 1:]
        return re.match(r"[^,\n}]*", entry[i:]).group(0).strip()
    return ""


def _joined(authors) -> set[str]:
    """Multi-part surnames written together: 'Lena d'Aubrac de Valmont' -> daubrac, daubracde, devalmont,
    daubracdevalmont, ... (consecutive word pairs/triples/all of each author name)."""
    try:
        names = json.loads(authors) if isinstance(authors, str) and authors.startswith("[") else [authors or ""]
    except ValueError:
        names = [authors or ""]
    out = set()
    for n in names:
        w = words(str(n))
        for i in range(len(w)):
            for j in range(i + 2, min(len(w), i + 4) + 1):
                out.add("".join(w[i:j]))
    return out


class MetaSearch:
    def __init__(self, bib: Bib, pool: sqlite3.Connection | None):
        self.bib, self.pool = bib, pool
        self._recs: dict[str, dict] | None = None
        self._sig = None
        self._lock = threading.Lock()

    def _records(self) -> dict[str, dict]:
        keys, entries = self.bib._load()
        sig = id(entries)
        with self._lock:
            if self._recs is not None and sig == self._sig:
                return self._recs
            recs: dict[str, dict] = {}
            if self.pool is not None:
                for r in self.pool.execute("SELECT key, title, year, authors, venue, doi, arxiv, is_review FROM papers "
                                           "WHERE key IS NOT NULL"):
                    try:
                        names = json.loads(r["authors"] or "[]")
                    except (TypeError, ValueError):
                        names = [r["authors"] or ""]
                    recs[r["key"]] = dict(key=r["key"], title=r["title"], year=r["year"], authors=r["authors"],
                                          venue=r["venue"], doi=r["doi"], arxiv=r["arxiv"], is_review=bool(r["is_review"]),
                                          _names=set(w for n in names for w in words(n)))
            for k, (e, _src) in entries.items():
                au = _field(e, "author")
                names = set(w for w in words(au.replace(" and ", " ")) if len(w) > 1)
                if k in recs:
                    recs[k]["_names"] |= names
                    continue
                y = (_field(e, "year") or _field(e, "date"))[:4]
                authors = [a.strip() for a in re.split(r"\s+and\s+", re.sub(r"\s+", " ", au)) if a.strip()]
                authors = [(a.split(",", 1)[1].strip() + " " + a.split(",", 1)[0].strip()) if "," in a else a for a in authors]
                recs[k] = dict(key=k, title=re.sub(r"[{}]", "", _field(e, "title")), year=int(y) if y.isdigit() else None,
                               authors=json.dumps([re.sub(r"[{}]", "", a) for a in authors], ensure_ascii=False),
                               venue=re.sub(r"[{}]", "", _field(e, "journaltitle") or _field(e, "journal")),
                               doi=_field(e, "doi") or None, arxiv=_field(e, "eprint") or None, is_review=False,
                               _names=names)
            for r in recs.values():
                r["_names"] |= _joined(r.get("authors"))
                r["_key"] = r["key"].lower()
                r["_keywords"] = set(re.findall(r"[a-z]+|\d+", norm(r["key"])))
                r["_title"] = set(words(r["title"] or ""))
            self._recs, self._sig = recs, sig
            return recs

    def search(self, q: str, k: int = 15) -> list[dict]:
        q = q.strip()
        toks = []
        for w in words(q):                               # 'Valmont2024' -> 'valmont', '2024'
            m = re.match(r"^([a-z]+)((?:1[89]|20)\d\d[a-z]?)$", w)
            toks += [m.group(1), m.group(2)] if m else [w]
        if not toks:
            return []
        years = [int(t[:4]) for t in toks if YEAR_RE.match(t)]
        terms = [t for t in toks if not YEAR_RE.match(t) and (len(t) > 1 or len(toks) == 1)]   # drop particles like d' l'

        qkey = re.sub(r"\s+", "", q).lower()
        hits = []
        for r in self._records().values():
            if years and r["year"] not in years:
                continue
            score, strong = 0.0, False
            if qkey == r["_key"]:
                score, strong = 100.0, True
            elif len(qkey) >= 3 and " " not in q and r["_key"].startswith(qkey):
                score, strong = 50.0 - 0.01 * len(r["_key"]), True
            ok = True
            for t in terms:
                if t in r["_names"] or t in r["_keywords"]:                  # exact surname / key word
                    score += 3 + (2 if t in r["_keywords"] else 0)             # key word = first author: rank first
                    strong = True
                elif (len(t) >= 4 and any(n.startswith(t) for n in r["_names"])) or (len(t) >= 3 and r["_key"].startswith(t)):
                    score += 2; strong = True                                 # prefix
                elif len(t) >= 4 and t in r["_key"]:
                    score += 2; strong = True                                 # surname inside the key (DeValmont)
                elif t in r["_title"]:
                    score += 1
                elif score < 50:
                    ok = False
                    break
            if not terms and years:
                ok = False                                   # a bare year is not a useful search
            title_hit = ok and not strong and len(terms) >= 3 and all(x in r["_title"] for x in terms)
            if ok and (strong or title_hit):
                hits.append((score + (0.5 * len(terms) if title_hit else 0), r["year"] or 0, r))
        hits.sort(key=lambda h: (-h[0], -h[1]))
        out = []
        for score, _y, r in hits[:k]:
            d = {x: v for x, v in r.items() if not x.startswith("_")}
            kind = "key" if score >= 50 or any(t in r["_keywords"] for t in terms) else \
                "author" if any(t in r["_names"] or (len(t) >= 4 and t in r["_key"]) for t in terms) else "title"
            d.update(score=score, passages=[], match=kind)
            out.append(d)
        return out
