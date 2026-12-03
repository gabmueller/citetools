"""Derive search topics (refengine topics.json format) from the document and the dropped papers. Deterministic.

Units: the chapters (or, for a one-chapter document, its sections), merged into at most `max_topics` groups. Per unit,
key phrases are ranked by TF-IDF over the document's sentences against a small generic background (so words every
paper uses score low), with bonuses for multi-word phrases, \\emph/\\textbf terms and heading words. The document's
"anchor" term (its most characteristic word, e.g. "graphene") is added to short queries so they stay on topic.
One more topic comes from the dropped papers: their titles, OpenAlex keywords and abstracts.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS

GENERIC = set("""
introduction conclusion conclusions summary outlook overview background motivation method methods methodology result
results discussion chapter chapters section sections figure figures fig table tables equation equations eq eqs ref refs
appendix work works paper papers thesis study studies article review show shows shown showed use used uses using case
cases value values order approach approaches example examples different large small high low number numbers based
given well first second third new recent recently important main typical typically respectively et al cf ie eg
including include includes various several many much possible possibly particular particularly therefore hence thus
however although whereas furthermore moreover addition additionally general generally specific specifically obtain
obtained present presented describe described discuss discussed consider considered allow allows allowed lead leads
make makes made provide provides provided find found need needs needed define defined defines term terms way ways
level levels part parts type types kind form forms set sets point points chapter's following previous next text
author authors data model models system systems process processes effect effects property properties field fields
measure measured measurement measurements result's significant significantly strong strongly simple simply clear
clearly due able known like likely related relation relevant range ranges amount factor factors change changes
increase increases increased decrease decreases reduced compared comparison similar similarly common commonly allow
""".split())
STOP = ENGLISH_STOP_WORDS | GENERIC
GENERIC_TITLES = {"introduction", "conclusion", "conclusions", "summary", "outlook", "summary and outlook",
                  "conclusion and outlook", "methods", "results", "discussion", "appendix", "background", "abstract",
                  "acknowledgements", "acknowledgments", "publications", "bibliography", "preface", "theory",
                  "experimental setup", "setup", "overview", "motivation"}
# generic scientific prose: phrases common here are not characteristic of the document
BACKGROUND = """
In this work we present a new method and discuss the results in detail.
The results show a clear improvement compared to previous work.
We describe the experimental setup and the measurement procedure in the following section.
The model is based on a simple theoretical description of the system.
Figure 1 shows the main results of the analysis as a function of time.
These findings are in good agreement with theoretical predictions and earlier studies.
The data were analysed with standard statistical methods.
A detailed discussion of the uncertainties is given in the appendix.
In the following chapter we introduce the basic concepts and the notation used throughout this thesis.
Finally, we summarise the main results and give an outlook on future work.
The performance of the method depends on several parameters that are discussed below.
Our approach allows a direct comparison between simulation and experiment.
The second part of this chapter is devoted to applications of the method.
Recent developments have led to a significant increase in sensitivity and accuracy.
We find that the effect is small but can be measured with high precision.
This approach has been used in many different fields of research.
The main advantage of the proposed scheme is its simplicity and robustness.
The results of the numerical simulations are summarised in Table 2.
The experimental results confirm the predictions of the model within the uncertainties.
Further improvements are expected from a better understanding of the systematic effects.
""".strip().splitlines()


@dataclass
class Unit:
    title: str
    text: str           # plain text
    emph: list[str]     # \emph / \textbf / \textit terms
    headings: list[str]
    chapter: int | None


# ------------------------------------------------------------------ LaTeX -> plain text
def plain(tex: str) -> str:
    t = re.sub(r"(?<!\\)%.*", "", tex)
    if "\\begin{document}" in t:
        t = t.split("\\begin{document}", 1)[1]
    t = t.split("\\end{document}", 1)[0]
    t = re.sub(r"\\begin\{(equation|align|gather|multline|eqnarray|tabular|tikzpicture|verbatim|lstlisting)\*?\}.*?"
               r"\\end\{\1\*?\}", " ", t, flags=re.S)
    t = re.sub(r"\$\$.*?\$\$|\\\[.*?\\\]|\\\(.*?\\\)", " ", t, flags=re.S)
    t = re.sub(r"\$[^$]*\$", " X ", t)
    t = re.sub(r"~?\\(cite[a-z]*|ref|cref|Cref|eqref|label|autoref|includegraphics|input|include|url|href)\*?"
               r"(\[[^\]]*\])*\{[^}]*\}", " ", t)
    t = re.sub(r"\\(emph|textbf|textit|textsc|mathrm|text|underline|section|subsection|subsubsection|chapter|paragraph|"
               r"caption)\*?(\[[^\]]*\])?\{", " ", t)
    t = re.sub(r"\\[a-zA-Z@]+\*?(\[[^\]]*\])?", " ", t)
    t = re.sub(r"[{}\\&_^#]", " ", t).replace("~", " ")
    return re.sub(r"\s+", " ", t).strip()


def emph_terms(tex: str) -> list[str]:
    t = re.sub(r"(?<!\\)%.*", "", tex)
    out = []
    for m in re.finditer(r"\\(emph|textbf|textit)\{([^{}$\\]{3,60})\}", t):
        w = re.sub(r"\s+", " ", m.group(2)).strip().lower()
        if 1 <= len(w.split()) <= 4:
            out.append(w)
    return out


def headings(tex: str, kinds=("chapter", "section", "subsection")) -> list[tuple[str, int, str]]:
    """(kind, offset, title) of the headings in a .tex text."""
    from citetools_cli.detect import clean_title
    t = re.sub(r"(?<!\\)%.*", "", tex)
    out = []
    for m in re.finditer(r"\\(chapter|section|subsection)\*?\s*(\[[^\]]*\])?\s*\{((?:[^{}]|\{[^{}]*\})*)\}", t):
        if m.group(1) in kinds:
            out.append((m.group(1), m.start(), clean_title(m.group(3))))
    return out


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text) if len(s.split()) >= 4]


def units_from_chapters(chapters: list[tuple[int, str, str]], max_units: int) -> list[Unit]:
    """chapters: (n, title, tex). Several chapters -> one unit each (merged to max_units); one chapter -> its sections."""
    units = []
    if len(chapters) == 1:
        n, title, tex = chapters[0]
        secs = [h for h in headings(tex, ("section",))]
        if len(secs) >= 2:
            t0 = re.sub(r"(?<!\\)%.*", "", tex)
            bounds = [o for _, o, _ in secs] + [len(t0)]
            pre = t0[:bounds[0]]
            for i, (_, o, st) in enumerate(secs):
                part = t0[o:bounds[i + 1]] + (pre if i == 0 else "")
                units.append(Unit(st, plain(part), emph_terms(part), [st], n))
    if not units:
        for n, title, tex in chapters:
            hs = [h for _, _, h in headings(tex)]
            units.append(Unit(title, plain(tex), emph_terms(tex), [title] + hs, n))
    units = [u for u in units if len(u.text.split()) >= 20]
    if len(units) > max_units:  # merge neighbours into max_units groups of similar size
        groups = [[] for _ in range(max_units)]
        for i, u in enumerate(units):
            groups[i * max_units // len(units)].append(u)
        units = [Unit(" / ".join(x.title for x in g), " ".join(x.text for x in g), sum((x.emph for x in g), []),
                      sum((x.headings for x in g), []), g[0].chapter) for g in groups if g]
    return units


# ------------------------------------------------------------------ phrase ranking
TOKEN = re.compile(r"[a-z][a-z0-9\-]*[a-z0-9]|[a-z]")


def tokens(s: str) -> list[str]:
    return TOKEN.findall(s.lower())


def ngrams(sent: str, nmax: int = 3) -> set[str]:
    toks = tokens(sent)
    out = set()
    for n in range(1, nmax + 1):
        for i in range(len(toks) - n + 1):
            g = toks[i:i + n]
            if any(w in STOP or len(w) < 3 or w[0].isdigit() for w in g):
                continue
            out.add(" ".join(g))
    return out


class PhraseModel:
    """Document frequency of phrases over the sentences of all units plus the generic background."""

    def __init__(self, units: list[Unit], extra_docs: list[str] = ()):
        docs = [ngrams(s) for u in units for s in sentences(u.text)] + [ngrams(s) for s in extra_docs]
        bg = [ngrams(s) for s in BACKGROUND]
        self.n = len(docs) + len(bg)
        self.df = Counter(g for d in docs + bg for g in d)
        self.bg = Counter(g for d in bg for g in d)

    def idf(self, g: str) -> float:
        return math.log((1 + self.n) / (1 + self.df[g])) + 1 - 2.0 * (self.bg[g] > 0)

    def rank(self, text: str, emph: list[str] = (), heads: list[str] = (), k: int = 12) -> list[tuple[str, float]]:
        tf = Counter(g for s in sentences(text) for g in ngrams(s))
        for e in emph:
            for g in ngrams(e):
                tf[g] += 2
        for h in heads:
            for g in ngrams(h):
                if " " in g or len(g) > 4:
                    tf[g] += 1
        sc = {}
        for g, c in tf.items():
            nw = g.count(" ") + 1
            if c < 2:
                continue
            sc[g] = (1 + math.log(c)) * self.idf(g) * (1.0, 1.8, 2.0)[nw - 1]
        ranked = sorted(sc.items(), key=lambda x: (-x[1], x[0]))
        out = []
        for g, s in ranked:  # drop phrases contained in (or containing) a better one
            if any(g in o or o in g for o, _ in out):
                continue
            out.append((g, round(s, 4)))
            if len(out) >= k:
                break
        return out


def anchor_term(units: list[Unit], pm: PhraseModel, paper_titles: list[str]) -> str:
    """The document's subject word: the content word in most sentences (document + dropped paper titles), not in the
    generic background."""
    text = " ".join(u.text for u in units)
    tf = Counter(w for s in sentences(text) + paper_titles for w in ngrams(s, 1) if not pm.bg[w])
    if not tf:
        return ""
    return sorted(tf.items(), key=lambda x: (-x[1], x[0]))[0][0]


def make_query(phrase: str, anchor: str) -> str:
    if anchor and anchor not in phrase.split() and len(phrase.split()) <= 2:
        return f"{phrase} {anchor}"
    return phrase


def slug(s: str, n: int = 40) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", s.lower())).strip("_")[:n] or "topic"


def derive(chapters: list[tuple[int, str, str]], papers: list[dict], quick: bool = False) -> dict:
    """chapters: (n, title, tex); papers: manifest entries (title, keywords, abstract). Returns {"topics": {...}}."""
    max_topics, nq = (2, 2) if quick else (6, 3)
    units = units_from_chapters(chapters, max_topics)
    ptexts = [p.get("title") or p.get("pdf_title") or "" for p in papers]
    pm = PhraseModel(units, extra_docs=[s for p in papers for s in sentences(p.get("abstract") or "")] + ptexts)
    anchor = anchor_term(units, pm, ptexts)
    topics, used = {}, set()
    for i, u in enumerate(units, start=1):
        ranked = pm.rank(u.text, u.emph, u.headings, k=12)
        queries = []
        t = u.title.strip()
        if t and t.lower() not in GENERIC_TITLES and len(t.split()) >= 2 and " / " not in t and len(t) <= 90:
            queries.append(make_query(t.lower(), anchor) if len(t.split()) <= 2 else t)
        multi = [g for g, _ in ranked if " " in g]  # single words make vague queries
        for g in multi:
            if len(queries) >= nq:
                break
            if any(g in q.lower() for q in queries) or g == anchor:
                continue
            q = make_query(g, anchor)
            if q.lower() not in used:
                queries.append(q)
        queries = [q for q in queries if not (q.lower() in used or used.add(q.lower()))]
        if not queries:
            continue
        name = f"ch{u.chapter}_{slug(u.title, 30)}" if u.chapter else slug(u.title)
        while name in topics:
            name += "_2"
        profile = "; ".join(dict.fromkeys([u.title] + [g for g, _ in ranked[:8] if g != u.title.lower()]))
        topics[name] = {"profile": profile, "queries": queries, **({"chapter": u.chapter} if u.chapter else {})}
    if papers:
        kw = Counter()
        for p in papers:
            for k in dict.fromkeys(x.lower() for x in (p.get("keywords") or [])):
                if (k in STOP or k in GENERIC_TITLES or k == anchor or "(" in k
                        or re.search(r"research and applications|properties of materials", k)):
                    continue
                kw[k] += 1
        ptext = " ".join(ptexts) + " " + " ".join(p.get("abstract") or "" for p in papers)
        ranked = pm.rank(ptext, heads=ptexts, k=10)
        # keywords shared by most papers first; multi-word before single words (more specific)
        cands = [k for k, _ in sorted(kw.items(), key=lambda x: (-x[1], " " not in x[0], x[0]))]
        cands += [g for g, _ in ranked if " " in g]
        queries = []
        for c in cands:
            if len(queries) >= (2 if quick else 4):
                break
            q = make_query(c, anchor)
            if q.lower() not in used:
                used.add(q.lower())
                queries.append(q)
        if queries:
            profile = "; ".join([t for t in ptexts if t][:6] + [k for k, _ in kw.most_common(6)])
            topics["your_papers"] = {"profile": profile, "queries": queries}
    note = ("Generated by `citetools init` from the document and the PDFs in papers/. Edit freely: the profile is a "
            "relevance target for ranking, the queries go to OpenAlex; \"chapter\" assigns a topic to a chapter. "
            "Queries already run are skipped when `citetools run` is repeated; new ones are searched.")
    return {"_note": note, "anchor": anchor, "topics": topics}


def chapters_tex(chapters: list[tuple[int, str, Path]]) -> list[tuple[int, str, str]]:
    return [(n, t, Path(p).read_text(errors="replace")) for n, t, p in chapters]
