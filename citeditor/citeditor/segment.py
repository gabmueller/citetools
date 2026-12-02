"""Split a LaTeX chapter into sentence units with an offset map back into the raw text.

Every plain-text character of a unit keeps the raw range [rs, re) it came from, so spans of the plain text can be
mapped back to positions in the .tex (needed for "cite after span"). Comments, display math, tabulars and floats
(except their captions) are skipped; `\\item`s and captions start their own units; `\\cite` commands are removed
from the plain text and recorded per unit.
"""
from __future__ import annotations

import bisect
import re
import unicodedata
from dataclasses import dataclass, field

MATH_ENVS = {"equation", "align", "gather", "multline", "eqnarray", "displaymath", "math", "split", "flalign",
             "alignat", "subequations"}
SKIP_ENVS = {"tabular", "tabularx", "tikzpicture", "comment", "verbatim", "lstlisting", "minted", "thebibliography",
             "pgfpicture", "axis"}
LIST_ENVS = {"itemize", "enumerate", "description"}
FLOAT_ENVS = {"figure", "table", "wrapfigure", "subfigure", "sidewaysfigure", "sidewaystable"}
SECTION_CMDS = {"chapter": 0, "section": 1, "subsection": 2, "subsubsection": 3, "paragraph": 4}
CITE_CMDS = {"cite", "citep", "citet", "citealp", "citealt", "autocite", "parencite", "textcite", "Cite", "nocite",
             "citeauthor", "footcite", "supercite"}
REF_CMDS = {"ref", "cref", "Cref", "eqref", "autoref", "pageref", "vref", "Vref", "nameref", "crefrange"}
DROP_ARGS = {"label": 1, "vspace": 1, "hspace": 1, "includegraphics": 1, "input": 1, "include": 1, "phantom": 1,
             "setlength": 2, "addcontentsline": 3, "bibliography": 1, "bibliographystyle": 1, "todo": 1,
             "footnote": 1, "marginpar": 1, "newcommand": 2, "renewcommand": 2, "color": 1, "graphicspath": 1,
             "hypersetup": 1, "pagestyle": 1, "thispagestyle": 1, "rule": 2}
UNITS = {"micro": "µ", "milli": "m", "pico": "p", "nano": "n", "kilo": "k", "mega": "M", "giga": "G", "centi": "c",
         "femto": "f", "kelvin": "K", "meter": "m", "metre": "m", "second": "s", "gram": "g", "tesla": "T",
         "gauss": "G", "hertz": "Hz", "watt": "W", "volt": "V", "ampere": "A", "joule": "J", "radian": "rad",
         "per": "/", "square": "sq ", "cubed": "^3", "squared": "^2", "percent": "%", "degree": "°", "minute": "min",
         "hour": "h", "litre": "L", "liter": "L", "newton": "N", "pascal": "Pa", "amu": "u", "dalton": "Da",
         "electronvolt": "eV", "bar": "bar", "torr": "Torr", "mol": "mol", "atomicmassunit": "u", "g": "g",
         "m": "m", "s": "s", "K": "K", "nK": "nK", "pK": "pK", "uK": "µK", "ms": "ms", "us": "µs", "mm": "mm",
         "um": "µm", "nm": "nm", "Hz": "Hz", "kHz": "kHz", "MHz": "MHz", "GHz": "GHz", "mW": "mW", "W": "W",
         "cm": "cm", "km": "km", "mg": "mg", "kg": "kg", "uT": "µT", "nT": "nT", "mT": "mT", "pm": "±"}
GREEK = {"alpha", "beta", "gamma", "delta", "epsilon", "varepsilon", "zeta", "eta", "theta", "vartheta", "iota",
         "kappa", "lambda", "mu", "nu", "xi", "pi", "rho", "sigma", "tau", "upsilon", "phi", "varphi", "chi", "psi",
         "omega", "Gamma", "Delta", "Theta", "Lambda", "Xi", "Pi", "Sigma", "Phi", "Psi", "Omega", "hbar", "ell",
         "nabla", "partial", "infty"}
MATH_SYMBOLS = {"pm": "±", "times": "×", "approx": "≈", "sim": "~", "cdot": "·", "leq": "≤", "geq": "≥", "le": "≤",
                "ge": "≥", "neq": "≠", "propto": "∝", "ll": "≪", "gg": "≫", "to": "→", "rightarrow": "→", "mp": "∓"}
TEXT_SYMBOLS = {"%": "%", "&": "&", "_": "_", "#": "#", "$": "$", "{": "{", "}": "}", " ": " ", ",": " ", ";": " ",
                ":": " ", "!": "", "/": "", "-": "", "@": ""}
ACCENTS = {"'": "\u0301", "`": "\u0300", '"': "\u0308", "^": "\u0302", "~": "\u0303", "=": "\u0304", ".": "\u0307",
           "u": "\u0306", "v": "\u030c", "H": "\u030b", "c": "\u0327", "k": "\u0328", "r": "\u030a"}
ABBREV = re.compile(r"(?:\b(?:e\.g|i\.e|et\s+al|cf|vs|resp|approx|ca|fig|figs|eq|eqs|ref|refs|sec|secs|ch|chap|tab|"
                    r"app|no|nos|vol|pp|dr|prof|st|nr|incl|esp|viz|w\.r\.t|a\.u|r\.h\.s|l\.h\.s))\.$",
                    re.IGNORECASE)
# a single capital letter before the period: an initial ("A. Einstein", "G.M.") unless it is a symbol from math or a
# unit after a number ("$h$.", "5 K.", "1 s." are sentence ends); lowercase single letters are never initials
INITIAL = re.compile(r"(?:^|[\s(.~])([A-Z])\.$")
BULLET = re.compile(r"[ \t]*- ")
# words that start a new sentence rather than follow an initial ("vitamin C. The ..." vs "by A. Einstein")
STARTERS = set("""a an the this that these those then there they we it its in on at by for from to with as if when
where while since thus hence here however therefore moreover furthermore also finally first second such our one both
each another so but and or after before during although though because using all most many some""".split())
SENT_END = ".!?"


@dataclass
class Unit:
    idx: int
    start: int
    end: int
    line: int
    line_end: int
    section: str
    kind: str                      # sentence | item | caption | heading
    plain: str
    norm: str
    cites: list[str]
    cite_cmds: list[dict]          # {start, end, close, keys}
    omap: list[tuple[int, int]] = field(repr=False)

    def public(self) -> dict:
        return dict(idx=self.idx, start=self.start, end=self.end, line=self.line, line_end=self.line_end,
                    section=self.section, kind=self.kind, plain=self.plain, norm=self.norm, cites=self.cites,
                    words=len(self.plain.split()))

    def raw_range(self, a: int, b: int) -> tuple[int, int]:
        """Raw [start, end) of plain characters [a, b)."""
        return self.omap[a][0], self.omap[b - 1][1]


def norm(s: str) -> str:
    """Anchor normalisation: lowercase, cites removed, punctuation stripped, whitespace collapsed."""
    s = unicodedata.normalize("NFKC", s or "")
    s = re.sub(r"\[cite:[^\]]*\]", " ", s)
    s = re.sub(r"~?\\cite[a-z]*\{[^}]*\}", " ", s)
    s = s.lower().replace("_", " ")
    s = re.sub(r"[^\w]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _match_brace(t: str, i: int, open_="{", close="}") -> int:
    """t[i] == open_; return index of the matching close (or len(t)-1)."""
    depth = 0
    n = len(t)
    j = i
    while j < n:
        c = t[j]
        if c == "\\":
            j += 2
            continue
        if c == open_:
            depth += 1
        elif c == close:
            depth -= 1
            if depth == 0:
                return j
        elif c == "%" and open_ == "{":
            k = t.find("\n", j)
            j = n if k < 0 else k
            continue
        j += 1
    return n - 1


def _skip_ws(t: str, i: int, newlines: bool = True) -> int:
    n = len(t)
    while i < n and t[i] in (" \t\r\n" if newlines else " \t\r"):
        if t[i] == "\n" and newlines:
            # do not skip across a blank line
            k = i + 1
            while k < n and t[k] in " \t\r":
                k += 1
            if k < n and t[k] == "\n":
                return i
        i += 1
    return i


def _skip_opt(t: str, i: int) -> int:
    j = _skip_ws(t, i)
    while j < len(t) and t[j] == "[":
        j = _match_brace(t, j, "[", "]") + 1
        j = _skip_ws(t, j)
    return j if j != _skip_ws(t, i) else i


def _skip_groups(t: str, i: int, n: int) -> int:
    j = i
    for _ in range(n):
        k = _skip_ws(t, j)
        k = _skip_opt(t, k)
        k = _skip_ws(t, k)
        if k < len(t) and t[k] == "{":
            j = _match_brace(t, k) + 1
        else:
            break
    return j


def clean_unit(s: str) -> str:
    out = []
    for m in re.finditer(r"\\([A-Za-z]+)|([^\\{}])", s):
        if m.group(1):
            name = m.group(1)
            out.append(UNITS.get(name, MATH_SYMBOLS.get(name, name if len(name) <= 3 else "")))
        else:
            out.append(m.group(2))
    return re.sub(r"\s+", " ", "".join(out)).strip()


def clean_inline(s: str) -> str:
    """Rough plain text of a short tex snippet (section titles)."""
    s = re.sub(r"%[^\n]*", "", s)
    s = re.sub(r"\\(cite[a-z]*|label)\{[^}]*\}", "", s)
    s = re.sub(r"\\[A-Za-z]+\*?", " ", s)
    s = re.sub(r"[{}$~]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


class _Scanner:
    def __init__(self, text: str):
        self.t = text
        self.n = len(text)
        self.units: list[Unit] = []
        self.section = ""
        self.kind = "sentence"
        self.buf: list[str] = []
        self.map: list[tuple[int, int]] = []
        self.cites: list[dict] = []
        self.suppress = 0              # >0: inside a float outside its caption
        self.groups: list[tuple] = []  # brace stack: (type, data)
        self.after_cite = False
        self.region_breaks: list[int] = []   # forced split points (buffer indices)
        self.mathidx: set[int] = set()       # buffer indices emitted from inline math or \qty/\si (symbols, units)
        self.in_math = 0
        self.bullet = False                  # inside a plain "- " bullet line (ends at the end of its line)
        self.lines = [0] + [m.end() for m in re.finditer("\n", text)]

    # ------------------------------------------------------------------ emission
    def emit(self, s: str, rs: int, re_: int):
        if self.suppress:
            return
        for ch in s:
            if ch.isspace():
                if not self.buf or self.buf[-1] == " ":
                    continue
                ch = " "
            elif ch in ".,;:!?)" and self.after_cite and self.buf and self.buf[-1] == " ":
                self.buf.pop()
                self.map.pop()
                self.mathidx.discard(len(self.buf))
            self.buf.append(ch)
            self.map.append((rs, re_))
            if self.in_math:
                self.mathidx.add(len(self.buf) - 1)
            self.after_cite = False

    def flush(self):
        while self.buf and self.buf[-1] == " ":
            self.buf.pop()
            self.map.pop()
        if self.buf:
            self._split_region("".join(self.buf), self.map, self.cites, self.region_breaks, self.mathidx)
        elif self.cites and self.units:
            # cites without own text (e.g. after a display equation) belong to the previous unit
            u = self.units[-1]
            for c in self.cites:
                u.cite_cmds.append(c)
                u.cites.extend(k for k in c["keys"] if k not in u.cites)
        self.buf, self.map, self.cites, self.region_breaks = [], [], [], []
        self.mathidx = set()
        self.after_cite = False

    def _split_region(self, plain: str, omap, cites, breaks, mathidx=frozenset()):
        bounds, s = [], 0
        while s < len(plain) and plain[s] == " ":
            s += 1
        forced = sorted(set(b for b in breaks if 0 < b < len(plain)))
        for j, ch in enumerate(plain):
            cut = None
            if ch in SENT_END and (j + 1 == len(plain) or plain[j + 1] == " "):
                k = j + 1
                while k < len(plain) and plain[k] in " ":
                    k += 1
                nxt = plain[k] if k < len(plain) else ""
                if nxt and (nxt.isupper() or nxt in "[\"“") and not (
                        ch == "." and self._abbrev(plain[s:j + 1], (j - 1) in mathidx, plain[k:k + 30])):
                    cut = j + 1
            if forced and j + 1 == forced[0]:
                cut = j + 1
                forced.pop(0)
            if cut is not None:
                bounds.append((s, cut))
                s = cut
                while s < len(plain) and plain[s] == " ":
                    s += 1
        if s < len(plain):
            bounds.append((s, len(plain)))
        first_kind = self.kind
        made = []
        for a, b in bounds:
            while b > a and plain[b - 1] == " ":
                b -= 1
            if b <= a:
                continue
            txt = plain[a:b]
            kind = first_kind if not made else ("item" if first_kind == "item" else
                                                "caption" if first_kind == "caption" else "sentence")
            if kind == "sentence" and txt.endswith(":") and len(txt.split()) <= 8 and not made and \
                    breaks and b in breaks:
                kind = "heading"
            om = omap[a:b]
            start, end = om[0][0], om[-1][1]
            line = bisect.bisect_right(self.lines, start)
            line_end = bisect.bisect_right(self.lines, max(start, end - 1))
            u = Unit(idx=len(self.units), start=start, end=end, line=line, line_end=line_end, section=self.section,
                     kind=kind, plain=txt, norm=norm(txt), cites=[], cite_cmds=[], omap=list(om))
            self.units.append(u)
            made.append(u)
        for c in cites:
            tgt = None
            for u in made:
                if u.start <= c["start"] < u.end:
                    tgt = u
                    break
            if tgt is None:
                prev = [u for u in made if u.end <= c["start"]]
                tgt = prev[-1] if prev else (made[0] if made else None)
            if tgt is not None:
                tgt.cite_cmds.append(c)
                tgt.cites.extend(k for k in c["keys"] if k not in tgt.cites)

    @staticmethod
    def _abbrev(s: str, symbol: bool = False, after: str = "") -> bool:
        """s ends with '.': is that period part of an abbreviation (no sentence end)?

        symbol: the character before the period came from inline math or a unit command."""
        if ABBREV.search(s):
            return True
        m = INITIAL.search(s)
        if not m:
            return False
        if symbol:
            return False                       # "$H$." or "\\qty{5}{\\kelvin}." ends a sentence
        k = m.start(1)
        if k > 0 and s[k - 1] == ".":
            return True                        # "G.M."
        before = s[:k].rstrip(" ~")
        if before[-1:].isdigit():
            return False                       # "cooled to 5 K."
        nxt = re.match(r"[A-Za-z]+", after)
        if nxt and nxt.group(0).lower() in STARTERS and not re.match(r"[A-Z]\.", after):
            return False                       # "vitamin C. Then ..."
        return True

    # ------------------------------------------------------------------ main loop
    def run(self) -> list[Unit]:
        t, n = self.t, self.n
        i = 0
        while i < n:
            if (i == 0 or t[i - 1] == "\n") and BULLET.match(t, i):
                # a plain "- " bullet line (notes in draft chapters): its own unit, like an \item
                self.flush()
                self.kind, self.bullet = "item", True
                i = BULLET.match(t, i).end()
                continue
            c = t[i]
            if c == "%":
                j = t.find("\n", i)
                j = n if j < 0 else j
                line_start = t.rfind("\n", 0, i) + 1
                if t[line_start:i].strip() == "" and j < n:
                    j += 1  # whole-line comment: swallow its newline too
                i = j
                continue
            if c == "\n" and self.bullet:
                self.flush()
                self.kind, self.bullet = "sentence", False
                k = i + 1
                while k < n and t[k] in " \t\r":
                    k += 1
                i = k if k < n and t[k] == "\n" else i + 1
                continue
            if c == "\n":
                k = i + 1
                while k < n and t[k] in " \t\r":
                    k += 1
                if k < n and t[k] == "\n":
                    self.flush()
                    i = k
                    continue
                self.emit(" ", i, i + 1)
                i += 1
                continue
            if c == "\\":
                i = self.command(i)
                continue
            if c == "$":
                if t.startswith("$$", i):
                    j = t.find("$$", i + 2)
                    self.flush()
                    i = n if j < 0 else j + 2
                    continue
                j = i + 1
                while j < n and not (t[j] == "$" and t[j - 1] != "\\"):
                    j += 1
                self.math(i + 1, j)
                i = j + 1
                continue
            if c == "{":
                self.groups.append(("plain", None))
                i += 1
                continue
            if c == "}":
                self.close_group(i)
                i += 1
                continue
            if c == "~":
                if t.startswith("\\cite", i + 1) or any(t.startswith("\\" + x + "{", i + 1) for x in CITE_CMDS):
                    i += 1
                    continue
                self.emit(" ", i, i + 1)
                i += 1
                continue
            self.emit(c, i, i + 1)
            i += 1
        self.flush()
        return self.units

    def close_group(self, i: int):
        if not self.groups:
            return
        typ, data = self.groups.pop()
        if typ == "caption":
            self.flush()
            self.kind, self.suppress = data
        elif typ == "color":
            if self.buf and "".join(self.buf).rstrip().endswith(":"):
                self.region_breaks.append(len(self.buf))
        elif typ == "skip":
            pass

    def math(self, a: int, b: int):
        """Inline math t[a:b] -> rough plain text."""
        self.in_math += 1
        try:
            self._math(a, b)
        finally:
            self.in_math -= 1

    def _math(self, a: int, b: int):
        t = self.t
        i = a
        while i < b:
            c = t[i]
            if c == "\\":
                m = re.match(r"\\([A-Za-z]+)", t[i:b])
                if not m:
                    i += 2
                    continue
                name = m.group(1)
                j = i + len(m.group(0))
                if name in ("qty", "SI", "si", "unit", "num"):
                    j = self.units_cmd(i, name, j)
                elif name in GREEK:
                    self.emit(name, i, j)
                elif name in MATH_SYMBOLS:
                    self.emit(MATH_SYMBOLS[name], i, j)
                elif name in ("mathrm", "text", "mathbf", "mathit", "textrm", "operatorname", "mathcal", "boldsymbol",
                              "bar", "vec", "hat", "tilde", "dot", "ddot", "textit", "textbf", "mathbb", "mathsf"):
                    pass
                elif name in REF_CMDS:
                    k = _skip_ws(t, j)
                    if k < b and t[k] == "{":
                        j = _match_brace(t, k) + 1
                    self.emit("[ref]", i, j)
                else:
                    self.emit(" ", i, j)
                i = j
                continue
            if c in "{}":
                i += 1
                continue
            self.emit(c, i, i + 1)
            i += 1

    def units_cmd(self, i: int, name: str, j: int) -> int:
        t = self.t
        j = _skip_opt(t, j)
        args = []
        nargs = 2 if name in ("qty", "SI") else 1
        for _ in range(nargs):
            k = _skip_ws(t, j)
            if k < self.n and t[k] == "{":
                e = _match_brace(t, k)
                args.append(t[k + 1:e])
                j = e + 1
            else:
                break
        if name in ("qty", "SI"):
            s = " ".join([clean_unit(args[0]) if args else "", clean_unit(args[1]) if len(args) > 1 else ""])
        else:
            s = clean_unit(args[0]) if args else ""
        if name in ("qty", "SI") and len(args) > 1:
            s = clean_unit(args[0]) + " " + clean_unit(args[1])
        self.in_math += 1
        try:
            self.emit(s.strip() or " ", i, j)
        finally:
            self.in_math -= 1
        return j

    def command(self, i: int) -> int:
        t, n = self.t, self.n
        if i + 1 >= n:
            return n
        c1 = t[i + 1]
        if not c1.isalpha():
            if c1 == "\\":
                self.emit(" ", i, i + 2)
                return _skip_opt(t, i + 2)
            if c1 == "[":
                j = t.find("\\]", i + 2)
                self.flush()
                return n if j < 0 else j + 2
            if c1 == "(":
                j = t.find("\\)", i + 2)
                j = n if j < 0 else j
                self.math(i + 2, j)
                return j + 2
            if c1 in ACCENTS and i + 2 < n:
                k = i + 2
                if t[k] == "{":
                    e = _match_brace(t, k)
                    base, j = t[k + 1:e], e + 1
                else:
                    base, j = t[k], k + 1
                base = base.replace("\\i", "i")
                ch = unicodedata.normalize("NFC", (base[:1] or "") + ACCENTS[c1]) + base[1:]
                self.emit(ch, i, j)
                return j
            self.emit(TEXT_SYMBOLS.get(c1, c1), i, i + 2)
            return i + 2
        m = re.match(r"[A-Za-z]+\*?", t[i + 1:i + 40])
        name = m.group(0)
        j = i + 1 + len(name)
        base = name.rstrip("*")
        if base in SECTION_CMDS:
            self.flush()
            k = _skip_opt(t, j)
            k = _skip_ws(t, k)
            if k < n and t[k] == "{":
                e = _match_brace(t, k)
                self.section = clean_inline(t[k + 1:e])
                return e + 1
            return k
        if base == "begin":
            return self.begin(i, j)
        if base == "end":
            k = _skip_ws(t, j)
            env = ""
            if k < n and t[k] == "{":
                e = _match_brace(t, k)
                env = t[k + 1:e].rstrip("*")
                j = e + 1
            self.flush()
            if env in FLOAT_ENVS and self.suppress:
                self.suppress -= 1
            if env in LIST_ENVS or env in FLOAT_ENVS:
                self.kind = "sentence"
            return j
        if base == "item":
            self.flush()
            self.kind = "item"
            k = _skip_ws(t, j)
            if k < n and t[k] == "[":
                k = _match_brace(t, k, "[", "]") + 1
            return k
        if base == "caption":
            self.flush()
            k = _skip_opt(t, j)
            k = _skip_ws(t, k)
            if k < n and t[k] == "{":
                self.groups.append(("caption", (self.kind, self.suppress)))
                self.kind, self.suppress = "caption", 0
                return k + 1
            return k
        if base in CITE_CMDS:
            k = j
            while True:
                k2 = _skip_ws(t, k)
                if k2 < n and t[k2] == "[":
                    k = _match_brace(t, k2, "[", "]") + 1
                else:
                    break
            k = _skip_ws(t, k)
            if k < n and t[k] == "{":
                e = _match_brace(t, k)
                keys = [x.strip() for x in t[k + 1:e].split(",") if x.strip()]
                start = i - 1 if i > 0 and t[i - 1] == "~" else i
                if not self.suppress:
                    self.cites.append(dict(start=start, cmd=i, end=e + 1, open=k, close=e, keys=keys))
                    if self.buf and self.buf[-1] != " ":
                        self.emit(" ", i, i)
                    self.after_cite = True
                return e + 1
            return k
        if base in REF_CMDS:
            k = _skip_ws(t, j)
            if k < n and t[k] == "{":
                e = _match_brace(t, k)
                self.emit("[ref]", i, e + 1)
                return e + 1
            return k
        if base in ("qty", "SI", "si", "unit", "num", "SIrange", "qtyrange"):
            return self.units_cmd(i, base if base in ("qty", "SI", "si", "unit", "num") else "qty", j)
        if base in DROP_ARGS:
            return _skip_groups(t, j, DROP_ARGS[base])
        if base == "textcolor":
            k = _skip_ws(t, j)
            if k < n and t[k] == "{":
                k = _match_brace(t, k) + 1
            k = _skip_ws(t, k)
            if k < n and t[k] == "{":
                self.groups.append(("color", None))
                return k + 1
            return k
        if base == "href":
            return _skip_groups(t, j, 1)
        if base in ("url",):
            k = _skip_ws(t, j)
            if k < n and t[k] == "{":
                e = _match_brace(t, k)
                self.emit(t[k + 1:e], k + 1, e)
                return e + 1
            return k
        if base in GREEK:
            self.emit(base, i, j)
            return j
        if base in ("ldots", "dots", "textellipsis"):
            self.emit("...", i, j)
            return j
        if base in ("textendash",):
            self.emit("–", i, j)
            return j
        if base in ("textemdash",):
            self.emit("—", i, j)
            return j
        if base in ("par", "newline", "linebreak"):
            self.emit(" ", i, j)
            return j
        # generic command: drop the name; following brace groups are processed as content
        if t[j:j + 1] == " " and base not in ("noindent", "centering"):
            pass
        return j

    def begin(self, i: int, j: int) -> int:
        t, n = self.t, self.n
        k = _skip_ws(t, j)
        if not (k < n and t[k] == "{"):
            return k
        e = _match_brace(t, k)
        env_full = t[k + 1:e]
        env = env_full.rstrip("*")
        j = e + 1
        self.flush()
        if env in MATH_ENVS or env in SKIP_ENVS:
            m = re.compile(r"\\end\s*\{" + re.escape(env_full) + r"\}").search(t, j)
            return n if not m else m.end()
        if env in LIST_ENVS:
            return _skip_opt(t, j)
        if env in FLOAT_ENVS:
            self.suppress += 1
            j = _skip_opt(t, j)
            if env == "wrapfigure":
                j = _skip_groups(t, j, 2)
            return j
        if env == "minipage":
            j = _skip_opt(t, j)
            return _skip_groups(t, j, 1)
        return _skip_opt(t, j)


def segment(text: str) -> list[Unit]:
    return _Scanner(text).run()


def unit_at(units: list[Unit], pos: int) -> Unit | None:
    """Unit containing raw offset pos (or the nearest following one on the same line)."""
    starts = [u.start for u in units]
    k = bisect.bisect_right(starts, pos) - 1
    if 0 <= k < len(units) and units[k].start <= pos <= units[k].end:
        return units[k]
    if k + 1 < len(units):
        return units[k + 1]
    return units[k] if units else None


def find_span(plain: str, span: str | None) -> tuple[int, int] | None:
    """Plain-text index range of span inside plain (exact, then case/whitespace-insensitive)."""
    if not span:
        return None
    k = plain.find(span)
    if k >= 0:
        return k, k + len(span)
    pat = r"\s+".join(re.escape(w) for w in span.split())
    if not pat:
        return None
    m = re.search(pat, plain, re.IGNORECASE)
    if m:
        return m.start(), m.end()
    # tolerate punctuation/markup differences: match on normalised words
    words = norm(span).split()
    if not words:
        return None
    toks = [(m.start(), m.end(), norm(m.group(0))) for m in re.finditer(r"[\w\[\]]+", plain)]
    toks = [x for x in toks if x[2]]
    for a in range(len(toks) - len(words) + 1):
        if all(toks[a + q][2] == words[q] for q in range(len(words))):
            return toks[a][0], toks[a + len(words) - 1][1]
    return None
