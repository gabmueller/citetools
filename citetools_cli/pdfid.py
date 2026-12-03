"""Identify a dropped PDF: DOI (metadata, then first-page text), arXiv id (file name, metadata, first-page text), else
the title (metadata title if plausible, else the largest text on page 1). Resolution against OpenAlex is separate
(`resolve`, with any client offering `work(ident)` and `search(query, n)`), so it can be tested without network.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>{}]+)", re.I)
ARXIV_NEW = re.compile(r"arxiv[:\s/]*(?:abs/|pdf/)?(\d{4}\.\d{4,5})(v\d+)?", re.I)
ARXIV_OLD = re.compile(r"arxiv[:\s/]*(?:abs/|pdf/)?([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?", re.I)
ARXIV_FILE = re.compile(r"^(\d{4}\.\d{4,5})(v\d+)?$")
BAD_META_TITLE = re.compile(r"^(untitled|microsoft word|title|document\d*|slide|\S+\.(docx?|tex|dvi|pdf|indd))", re.I)


def norm(t: str | None) -> str:
    t = unicodedata.normalize("NFKD", t or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def clean_doi(d: str) -> str:
    d = d.strip().rstrip(".,;:)]}>'\"")
    d = re.sub(r"(\.|/)(pdf|full|abstract|html|epdf)$", "", d, flags=re.I)
    return d.lower()


def dois_in(text: str) -> list[str]:
    out = []
    for m in DOI_RE.finditer(text or ""):
        d = clean_doi(m.group(1))
        if d.startswith("10.48550/arxiv"):  # arXiv DOI: handled as arXiv id
            continue
        out.append(d)
    return list(dict.fromkeys(out))


def arxiv_in(text: str) -> str | None:
    m = ARXIV_NEW.search(text or "") or ARXIV_OLD.search(text or "")
    if m:
        return m.group(1)
    m = re.search(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})", text or "", re.I)
    return m.group(1) if m else None


def plausible_title(t: str | None) -> bool:
    t = (t or "").strip()
    return bool(t) and len(t.split()) >= 3 and len(t) <= 300 and not BAD_META_TITLE.match(t)


def largest_text(page) -> str:
    """Text of the largest font on the page (the title in nearly every paper), skipping tiny fragments."""
    spans = []
    for b in page.get_text("dict").get("blocks", []):
        for line in b.get("lines", []):
            if line.get("dir", (1, 0))[0] < 0.9:  # rotated text (arXiv sidebar)
                continue
            for s in line.get("spans", []):
                txt = s.get("text", "").strip()
                if txt and not re.search(r"arxiv:\s*\S+|^\d+$", txt, re.I):  # arXiv stamp, page numbers
                    spans.append((round(s["size"], 1), s["bbox"][1], txt))
    for size in sorted({s for s, _, _ in spans}, reverse=True):
        sel = [(y, t) for s, y, t in spans if abs(s - size) <= 0.6]
        text = re.sub(r"\s+", " ", " ".join(t for _, t in sorted(sel, key=lambda x: x[0]))).strip()
        if len(re.findall(r"[A-Za-z]{2,}", text)) >= 3:
            return text[:300]
    return ""


def identify(path: Path) -> dict:
    """{'doi', 'arxiv', 'title', 'via', 'dois' (all DOI candidates on page 1), 'text' (pages 1-2, for checks)}."""
    import fitz  # PyMuPDF
    info = {"file": path.name, "doi": None, "meta_doi": None, "arxiv": None, "title": "", "dois": [], "text": "", "via": None}
    m = ARXIV_FILE.match(path.stem)
    if m:
        info["arxiv"] = m.group(1)
    try:
        doc = fitz.open(path)
    except Exception as e:  # noqa: BLE001
        info["error"] = f"cannot open PDF: {e}"
        return info
    try:
        meta = doc.metadata or {}
        p1 = doc[0].get_text() if doc.page_count else ""
        p2 = doc[1].get_text() if doc.page_count > 1 else ""
        info["text"] = (p1 + "\n" + p2)[:20000]
        meta_txt = " ".join(str(meta.get(k) or "") for k in ("subject", "keywords", "title", "doi"))
        md = dois_in(meta_txt)
        info["dois"] = list(dict.fromkeys(md + dois_in(p1)))
        info["meta_doi"] = md[0] if md else None
        info["arxiv"] = info["arxiv"] or arxiv_in(meta_txt) or arxiv_in(p1)
        info["title"] = meta.get("title").strip() if plausible_title(meta.get("title")) else ""
        if not info["title"] and doc.page_count:
            info["title"] = largest_text(doc[0])
    finally:
        doc.close()
    info["doi"] = info["dois"][0] if info["dois"] else None
    return info


def title_in_text(title: str, text: str, threshold: int = 85) -> bool:
    """Does the resolved title appear in the PDF's first pages? (guards against DOIs of cited references)"""
    from rapidfuzz import fuzz
    nt, tx = norm(title), norm(text)
    if not nt:
        return False
    if nt in tx:
        return True
    return fuzz.partial_ratio(nt, tx) >= threshold


def resolve(info: dict, oa) -> tuple[dict | None, str | None]:
    """(OpenAlex work, via) for an identified PDF. `oa` offers work(ident) and search(query, n)."""
    from rapidfuzz import fuzz
    text = info.get("text") or ""
    for doi in info.get("dois") or []:
        w = oa.work(f"doi:{doi}")
        # page-1 DOIs can belong to cited works: accept only when the title is in the PDF (metadata DOIs are trusted)
        if w and (doi == info.get("meta_doi") or title_in_text(w.get("title") or "", text)):
            return w, "doi"
    if info.get("arxiv"):
        w = oa.work(f"doi:10.48550/arxiv.{info['arxiv']}")
        if w:
            return w, "arxiv"
    title = info.get("title") or ""
    if len(norm(title)) >= 12:
        for w in oa.search(re.sub(r"[^\w\s\-]", " ", title), n=5) or []:
            if fuzz.ratio(norm(w.get("title")), norm(title)) >= 90 or (
                    fuzz.token_set_ratio(norm(w.get("title")), norm(title)) >= 95 and len(norm(w.get("title"))) > 20):
                return w, "title"
    if info.get("arxiv") and title:  # arXiv preprint only indexed under its published version
        for w in oa.search(re.sub(r"[^\w\s\-]", " ", title), n=5) or []:
            if title_in_text(w.get("title") or "", text, 90):
                return w, "arxiv-title"
    return None, None


def key_from_filename(stem: str, taken: set[str]) -> str:
    """Citation key for an unresolved PDF: CamelCase ASCII of the file name (letters first), made unique."""
    s = unicodedata.normalize("NFKD", stem)
    s = "".join(c for c in s if not unicodedata.combining(c))
    parts = re.findall(r"[A-Za-z0-9]+", s)
    k = "".join(p[:1].upper() + p[1:] for p in parts)[:40] or "Paper"
    if not k[0].isalpha():
        k = "Paper" + k
    base, i = k, 1
    while k in taken:
        i += 1
        k = f"{base}{i}"
    return k
