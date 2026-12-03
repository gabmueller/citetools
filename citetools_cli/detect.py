"""Find the LaTeX document in a project folder: the main file and its chapters, and the bibliography.

Deterministic, no network. Conventions (first match wins):
  1. a .tex file with \\documentclass (preferring main.tex / thesis.tex, then the one with most \\input/\\include);
     its \\input / \\include / \\subfile / \\import files after \\begin{document} that contain prose become the chapters
     (nested includes are followed); a single-file document is one chapter;
  2. otherwise loose .tex files with prose in the folder, else in <folder>/chapters/ (sorted by name).
Bib: \\addbibresource / \\bibliography of the main file (or a chapter), else a .bib in the document folder or the project
folder (references.bib preferred), else a new empty references.bib next to the document.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = {".citetools", ".git", "papers", "node_modules", ".venv", "__pycache__", "build", "out"}
INCLUDE = re.compile(r"\\(input|include|subfile|subfileinclude)\s*\{([^}]+)\}|\\(sub)?import\*?\s*\{([^}]*)\}\s*\{([^}]+)\}")
BIBRES = re.compile(r"\\(addbibresource|addglobalbib|bibliography)\s*(\[[^\]]*\])?\s*\{([^}]+)\}")
HEADING = re.compile(r"\\(chapter|section)\*?\s*(\[[^\]]*\])?\s*\{((?:[^{}]|\{[^{}]*\})*)\}")
BIB_ENTRY = re.compile(r"^\s*@(\w+)\s*[{(]", re.M)


@dataclass
class Chapter:
    path: Path
    title: str


@dataclass
class Document:
    root: Path                       # LaTeX root (directory of the main file, or of the loose chapters)
    main: Path | None                # file with \documentclass, if any
    chapters: list[Chapter]
    bib: Path
    bib_created: bool = False
    bib_entries: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def chapters_dir(self) -> Path:
        """Directory that holds the chapters (the editor lists the .tex files of one directory)."""
        dirs = [c.path.parent for c in self.chapters]
        if not dirs:
            return self.root
        best = max(sorted(set(dirs)), key=dirs.count)
        return best


def strip_comments(tex: str) -> str:
    return re.sub(r"(?<!\\)%.*", "", tex)


def has_documentclass(path: Path) -> bool:
    try:
        return bool(re.search(r"^\s*\\documentclass", strip_comments(path.read_text(errors="replace")), re.M))
    except OSError:
        return False


def prose_words(tex: str) -> int:
    """Rough number of prose words: comments, math, environments' arguments and commands removed."""
    t = strip_comments(tex)
    if "\\begin{document}" in t:
        t = t.split("\\begin{document}", 1)[1]
    t = re.sub(r"\$\$.*?\$\$|\$[^$]*\$|\\\[.*?\\\]|\\\(.*?\\\)", " ", t, flags=re.S)
    t = re.sub(r"\\begin\{(equation|align|gather|tabular|tikzpicture)\*?\}.*?\\end\{\1\*?\}", " ", t, flags=re.S)
    t = re.sub(r"\\[a-zA-Z@]+\*?(\[[^\]]*\])?", " ", t)
    return len(re.findall(r"[A-Za-z]{2,}", t))


def _resolve_tex(name: str, base: Path) -> Path | None:
    name = name.strip()
    for cand in (base / name, base / f"{name}.tex"):
        if cand.is_file():
            return cand.resolve()
    return None


def includes(path: Path, root: Path, body_only: bool) -> list[Path]:
    """Files included by `path` (resolved against the LaTeX root, as LaTeX does, then against the file's own dir)."""
    tex = strip_comments(path.read_text(errors="replace"))
    if body_only and "\\begin{document}" in tex:
        tex = tex.split("\\begin{document}", 1)[1]
    out = []
    for m in INCLUDE.finditer(tex):
        if m.group(2):
            name, bases = m.group(2), [root, path.parent]
        else:
            name, bases = m.group(5), [path.parent / m.group(4), root / m.group(4)]
        for b in bases:
            p = _resolve_tex(name, b)
            if p:
                out.append(p)
                break
    return out


def collect(path: Path, root: Path, seen: set, depth: int = 0) -> list[Path]:
    """Depth-first list of files with prose, starting at `path` (the file itself first if it has prose)."""
    if path in seen or depth > 4:
        return []
    seen.add(path)
    out = []
    tex = path.read_text(errors="replace")
    body = strip_comments(tex)
    if "\\begin{document}" in body:
        body = body.split("\\begin{document}", 1)[1]
    own = INCLUDE.sub(" ", body)
    if prose_words(own) >= 30:
        out.append(path)
    for p in includes(path, root, body_only=depth == 0):
        out += collect(p, root, seen, depth + 1)
    return out


def pretty_name(stem: str) -> str:
    s = re.sub(r"^(ch(apter)?)?[\s_\-]*\d+[\s_\-.]*", "", stem, flags=re.I) or stem
    s = re.sub(r"[_\-]+", " ", s).strip()
    return s[:1].upper() + s[1:] if s else stem


def clean_title(t: str) -> str:
    t = re.sub(r"\\[a-zA-Z]+\*?\s*", " ", t)
    t = re.sub(r"[{}$~]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def chapter_title(path: Path) -> str:
    tex = strip_comments(path.read_text(errors="replace"))
    for kind in ("chapter", "section"):
        for m in HEADING.finditer(tex):
            if m.group(1) == kind:
                t = clean_title(m.group(3))
                if t:
                    return t
    return pretty_name(path.stem)


def tex_candidates(d: Path) -> list[Path]:
    return sorted(p.resolve() for p in d.glob("*.tex") if p.is_file())


def find_main(search: Path) -> Path | None:
    cands = [p for p in tex_candidates(search) if has_documentclass(p)]
    if not cands:
        for sub in sorted(x for x in search.iterdir() if x.is_dir() and x.name not in SKIP_DIRS and not x.name.startswith(".")):
            cands += [p for p in tex_candidates(sub) if has_documentclass(p)]
    if not cands:
        return None
    pref = [p for p in cands if p.stem.lower() in ("main", "thesis", "dissertation", "paper", "manuscript")]
    if pref:
        return pref[0]
    return max(cands, key=lambda p: (len(includes(p, p.parent, True)), -len(str(p))))


def find_document(folder: Path, doc: Path | None = None) -> tuple[Path | None, Path, list[Path]]:
    """(main file or None, LaTeX root, chapter files)."""
    folder = folder.resolve()
    if doc is not None:
        doc = doc.resolve()
        if doc.is_file():
            root = doc.parent
            if has_documentclass(doc):
                return doc, root, collect(doc, root, set())
            return None, root, [doc]
        folder = doc
    main = find_main(folder)
    if main:
        root = main.parent
        return main, root, collect(main, root, set())
    for d in (folder, folder / "chapters"):
        if d.is_dir():
            files = [p for p in tex_candidates(d) if prose_words(p.read_text(errors="replace")) >= 30]
            if files:
                return None, folder, files
    return None, folder, []


def bib_from_tex(files: list[Path], root: Path) -> list[Path]:
    out = []
    for f in files:
        for m in BIBRES.finditer(strip_comments(f.read_text(errors="replace"))):
            for name in m.group(3).split(","):
                name = name.strip()
                if not name:
                    continue
                if not name.endswith(".bib"):
                    name += ".bib"
                for b in (root, f.parent):
                    p = (b / name)
                    if p.is_file():
                        out.append(p.resolve())
                        break
    return list(dict.fromkeys(out))


def count_bib_entries(path: Path) -> int:
    try:
        txt = path.read_text(errors="replace")
    except OSError:
        return 0
    return sum(1 for m in BIB_ENTRY.finditer(txt) if m.group(1).lower() not in ("string", "comment", "preamble"))


def find_bib(folder: Path, root: Path, main: Path | None, chapters: list[Path], bib: Path | None = None,
             create: bool = True) -> tuple[Path, bool]:
    """(bib path, created). Creates an empty references.bib in the LaTeX root when there is none (create=True)."""
    if bib is not None:
        bib = bib.resolve()
        if not bib.exists() and create:
            bib.parent.mkdir(parents=True, exist_ok=True)
            bib.write_text("")
            return bib, True
        return bib, False
    found = bib_from_tex(([main] if main else []) + chapters, root)
    if found:
        # with several resources: the one with most entries is the working bibliography
        return max(found, key=lambda p: (count_bib_entries(p), p.name == "references.bib")), False
    for d in (root, folder.resolve()):
        bibs = sorted(d.glob("*.bib"))
        if bibs:
            pref = [b for b in bibs if b.name == "references.bib"]
            return (pref[0] if pref else max(bibs, key=count_bib_entries)).resolve(), False
    p = root / "references.bib"
    if create:
        p.write_text("")
    return p.resolve(), create


def detect(folder: Path, doc: Path | None = None, bib: Path | None = None, create_bib: bool = True) -> Document:
    main, root, files = find_document(folder, doc)
    chapters = [Chapter(p, chapter_title(p)) for p in files]
    warnings = []
    if not chapters:
        warnings.append("no LaTeX document found (no .tex file with prose); use --doc PATH")
    b, created = find_bib(folder, root, main, files, bib, create=create_bib and bool(chapters))
    d = Document(root=root, main=main, chapters=chapters, bib=b, bib_created=created,
                 bib_entries=count_bib_entries(b) if b.exists() else 0, warnings=warnings)
    cd = d.chapters_dir
    outside = [c.path.name for c in chapters if c.path.parent != cd]
    if outside:
        warnings.append(f"chapters in other folders than {os.path.relpath(cd, folder)}/ are matched, but the browser "
                        f"editor lists only that folder: {', '.join(outside)}")
    return d
