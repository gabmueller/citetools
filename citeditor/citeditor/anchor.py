"""Text anchoring: map stored anchors (normalised sentence text) to the current sentence units.

Order: (1) exact normalised match, (2) containment (for imported statements / idea excerpts), (3) fuzzy match
(max of difflib-like ratio and a coverage-guarded token-set ratio) >= THRESHOLD, ties broken by distance to the
old line, (4) orphaned (None).
"""
from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz

from .segment import Unit, norm

THRESHOLD = 0.72


@dataclass
class Match:
    unit: Unit | None
    score: float
    how: str            # exact | contain | fuzzy | orphan


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    r = fuzz.ratio(a, b) / 100.0
    ta, tb = set(a.split()), set(b.split())
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if big and len(small & big) / len(big) >= 0.5:
        r = max(r, 0.9 * fuzz.token_set_ratio(a, b) / 100.0)
    return r


def _nearest(cands: list[tuple[float, Unit]], line_hint: float | None) -> tuple[float, Unit]:
    best = max(s for s, _ in cands)
    top = [(s, u) for s, u in cands if s >= best - 0.01]
    if line_hint is None or len(top) == 1:
        return top[0]
    return min(top, key=lambda su: abs(su[1].line - line_hint))


def resolve(anchors: list[tuple[str, float | None]], units: list[Unit], allow_contain: bool = False,
            threshold: float = THRESHOLD) -> dict[tuple[str, float | None], Match]:
    """anchors: list of (anchor_norm, line_hint). Returns {(anchor, hint): Match}."""
    by_norm: dict[str, list[Unit]] = {}
    for u in units:
        by_norm.setdefault(u.norm, []).append(u)
    out: dict = {}
    exact_units: set[int] = set()
    pending = []
    for a, hint in dict.fromkeys(anchors):
        us = by_norm.get(a)
        if us:
            s, u = _nearest([(1.0, x) for x in us], hint)
            out[(a, hint)] = Match(u, 1.0, "exact")
            exact_units.add(u.idx)
        else:
            pending.append((a, hint))
    free = [u for u in units if u.idx not in exact_units and u.norm]
    for a, hint in pending:
        if not a:
            out[(a, hint)] = Match(None, 0.0, "orphan")
            continue
        if allow_contain and len(a.split()) >= 5:
            cont = [(len(u.norm), u) for u in units if a in u.norm]
            if cont:
                # the smallest unit containing the excerpt
                m = min(x for x, _ in cont)
                _, u = _nearest([(1.0, u) for x, u in cont if x == m], hint)
                out[(a, hint)] = Match(u, 0.99, "contain")
                continue
        cands = [(similarity(a, u.norm), u) for u in free]
        cands = [(s, u) for s, u in cands if s >= threshold]
        if cands:
            s, u = _nearest(cands, hint)
            out[(a, hint)] = Match(u, s, "fuzzy")
        else:
            out[(a, hint)] = Match(None, 0.0, "orphan")
    return out


def anchor_of(text: str) -> str:
    return norm(text)
