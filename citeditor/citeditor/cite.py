"""Compute the text edit for inserting citation keys into a sentence unit.

All functions return an edit dict {from, to, text} on the raw tex (or None when nothing needs to change).
"""
from __future__ import annotations

import re

from .segment import ABBREV, Unit, find_span

PUNCT_END = ".!?:;"
# a sentence-final period that also ends an abbreviation ("..., K, etc.") must stay next to the abbreviation
END_ABBREV = re.compile(r"\b(?:etc|al|usw|bzw)\.$", re.IGNORECASE)


# parenthetical cite commands a key can be added to without changing what the citation says; textual ones
# (\textcite, \citet), \nocite, \citeauthor and any command with optional arguments ([p.~3], [see][]) get a new
# \cite next to them instead
MERGE_CMDS = {"cite", "Cite", "citep", "citealp", "citealt", "parencite", "Parencite", "autocite", "Autocite",
              "supercite", "footcite"}


def _mergeable(text: str, cmd: dict) -> bool:
    if "cmd" not in cmd:
        return True
    m = re.match(r"\\([A-Za-z]+)\*?", text[cmd["cmd"]:cmd["open"]])
    return bool(m) and m.group(1) in MERGE_CMDS and text[m.end() + cmd["cmd"]:cmd["open"]].strip() == ""


def _merge(text: str, cmd: dict, keys: list[str]) -> dict | None:
    have = [k.strip() for k in text[cmd["open"] + 1:cmd["close"]].split(",") if k.strip()]
    add = [k for k in keys if k not in have]
    if not add:
        return None
    if not _mergeable(text, cmd):
        return _new_cite(add, text, cmd["close"] + 1)
    sep = "," if have else ""
    return {"from": cmd["close"], "to": cmd["close"], "text": sep + ",".join(add)}


def _cmd_ending_at(unit: Unit, text: str, pos: int) -> dict | None:
    """A cite command whose end is at pos (ignoring whitespace in between)."""
    for c in unit.cite_cmds:
        between = text[c["end"]:pos]
        if c["end"] <= pos and between.strip() == "":
            return c
    return None


def _cmd_starting_at(unit: Unit, text: str, pos: int) -> dict | None:
    for c in unit.cite_cmds:
        between = text[pos:c["cmd"]]
        if c["cmd"] >= pos and re.fullmatch(r"[ \t~]*", between):
            return c
    return None


def _new_cite(keys: list[str], text: str, pos: int) -> dict:
    prev = text[pos - 1] if pos > 0 else "\n"
    lead = "" if prev in " \t\n~" else "~"
    return {"from": pos, "to": pos, "text": f"{lead}\\cite{{{','.join(keys)}}}"}


def _dedup(keys: list[str]) -> list[str]:
    return [k for k in dict.fromkeys(k.strip() for k in keys) if k]


def cite_at_end(text: str, unit: Unit, keys: list[str]) -> dict | None:
    keys = _dedup(keys)
    plain = unit.plain
    last = len(plain) - 1
    if last >= 0 and plain[last] in PUNCT_END:
        p = unit.omap[last][0]
        # existing cite right before the punctuation: merge
        c = _cmd_ending_at(unit, text, p)
        if c:
            return _merge(text, c, keys)
        # existing cite right after the punctuation (".~\cite{x}" style): merge
        c = _cmd_starting_at(unit, text, unit.omap[last][1])
        if c:
            return _merge(text, c, keys)
        if plain[last] == "." and (END_ABBREV.search(plain) or ABBREV.search(plain)):
            return _new_cite(keys, text, unit.omap[last][1])   # "etc.~\cite{x}": keep the abbreviation's period
        q = p
        while q > unit.start and text[q - 1] in " \t\n":
            q -= 1
        return _new_cite(keys, text, q) if q == p else {"from": q, "to": p, "text": _new_cite(keys, text, q)["text"]}
    end = unit.end
    c = _cmd_starting_at(unit, text, end) or _cmd_ending_at(unit, text, end)
    if c:
        return _merge(text, c, keys)
    return _new_cite(keys, text, end)


def _math_close(text: str, start: int, pos: int) -> int | None:
    """If pos lies inside inline math ($...$ or \\(...\\)) that opened after start, the index after its end."""
    i, n = start, len(text)
    while i < pos:
        c = text[i]
        if c == "\\":
            if text.startswith("\\(", i):
                j = text.find("\\)", i + 2)
                if j < 0 or j + 2 > pos:
                    return None if j < 0 else j + 2
                i = j + 2
                continue
            i += 2
            continue
        if c == "%":
            k = text.find("\n", i)
            i = n if k < 0 else k
            continue
        if c == "$":
            j = i + 1
            while j < n and not (text[j] == "$" and text[j - 1] != "\\"):
                j += 1
            if j >= pos:
                return j + 1 if j < n else None
            i = j + 1
            continue
        i += 1
    return None


def _leave_groups(text: str, unit: Unit, pos: int) -> int:
    """Move pos out of inline math and formatting groups (\\textit{...}) that end right there."""
    for _ in range(20):
        m = _math_close(text, unit.start, pos)
        if m is not None:
            pos = m
            continue
        if pos < unit.end and text[pos] == "}":
            pos += 1
            continue
        break
    return pos


def cite_after_span(text: str, unit: Unit, keys: list[str], span: str) -> dict | None:
    keys = _dedup(keys)
    r = find_span(unit.plain, span)
    if r is None:
        raise ValueError("span not found in sentence")
    a, b = r
    if b >= len(unit.plain) or unit.plain[b:].strip() in ("", *PUNCT_END):
        return cite_at_end(text, unit, keys)
    pos = _leave_groups(text, unit, unit.omap[b - 1][1])
    c = _cmd_starting_at(unit, text, pos)
    if c:
        return _merge(text, c, keys)
    return _new_cite(keys, text, pos)


def cite_at_cursor(text: str, unit: Unit | None, keys: list[str], pos: int) -> dict | None:
    keys = _dedup(keys)
    pos = max(0, min(pos, len(text)))
    if unit is not None:
        for c in unit.cite_cmds:
            if c["cmd"] <= pos <= c["end"]:
                return _merge(text, c, keys)
        c = _cmd_starting_at(unit, text, pos) or _cmd_ending_at(unit, text, pos)
        if c:
            return _merge(text, c, keys)
    m = re.compile(r"\\cite[a-z]*\{[^}]*\}").search(text, max(0, pos - 200))
    while m and m.start() <= pos:
        if m.start() <= pos <= m.end():
            close = m.end() - 1
            return _merge(text, {"cmd": m.start(), "open": text.index("{", m.start()), "close": close}, keys)
        m = re.compile(r"\\cite[a-z]*\{[^}]*\}").search(text, m.end())
    return _new_cite(keys, text, pos)


def apply(text: str, edit: dict | None) -> str:
    if not edit:
        return text
    return text[:edit["from"]] + edit["text"] + text[edit["to"]:]
