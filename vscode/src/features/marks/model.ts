/**
 * Feature A, pure part (no VS Code imports; unit-tested in test/unit/marks.test.ts).
 *
 * Mirrors static/app.js of the web UI: effective status, per-unit state (open / needs / engine / done),
 * gutter state per line (highest rank wins), card order, and "which unit is the cursor in".
 */
import type { DataResponse, SegmentResponse, Suggestion, Unit } from "../../api";

export type UnitMark = "open" | "needs" | "engine" | "done" | "";

export const MARK_RANK: Record<UnitMark, number> = { open: 4, needs: 3, engine: 2, done: 1, "": 0 };

const SRC_ORDER: Record<string, number> = { review: 0, ideas: 1, manual: 2, live: 3, engine: 4 };
const VERDICT_ORDER: Record<string, number> = { supports: 0, review: 1, example: 2, method: 3, background: 4,
  qualifies: 5, differs: 6, contradicts: 7, engine: 8, manual: 8 };
const CONF_ORDER: Record<string, number> = { high: 0, medium: 1, low: 2 };
const STATUS_ORDER: Record<string, number> = { open: 0, cited: 1, skipped: 2, rejected: 3 };

export interface UnitState {
  open: number;
  engineOpen: number;
  cited: number;
  skipped: number;
  needs: boolean;
  comments: number;
  total: number;
  mark: UnitMark;
}

/** Effective status of a suggestion in the current segmentation (cited if its key is in the unit's \cite). */
export function effStatus(seg: SegmentResponse, s: Suggestion): string {
  return seg.suggestions[String(s.id)]?.st ?? s.status;
}

/** Unit index of a stored anchor, or null. */
export function unitOfAnchor(seg: SegmentResponse, anchor: string): number | null {
  const u = seg.anchors[anchor];
  return u === undefined ? null : u;
}

/** Suggestions grouped by unit index (orphans are left out). */
export function byUnit(seg: SegmentResponse, data: DataResponse): Map<number, Suggestion[]> {
  const out = new Map<number, Suggestion[]>();
  for (const s of data.suggestions) {
    const m = seg.suggestions[String(s.id)];
    if (!m || m.u === null || m.u === undefined) continue;
    if (!out.has(m.u)) out.set(m.u, []);
    out.get(m.u)!.push(s);
  }
  return out;
}

/** Per-unit state, like unitState() in app.js. */
export function unitStates(seg: SegmentResponse, data: DataResponse): UnitState[] {
  const groups = byUnit(seg, data);
  const needsBy = new Set<number>();
  for (const n of data.sentence_notes ?? []) {
    if (!n.needs_citation) continue;
    const u = unitOfAnchor(seg, n.anchor);
    if (u !== null) needsBy.add(u);
  }
  const cmts = new Map<number, number>();
  for (const c of data.comments ?? []) {
    if (c.status === "resolved") continue;
    const u = unitOfAnchor(seg, c.anchor);
    if (u !== null) cmts.set(u, (cmts.get(u) ?? 0) + 1);
  }
  return seg.units.map((u, i) => {
    const ss = groups.get(i) ?? [];
    let open = 0, engineOpen = 0, cited = 0, skipped = 0;
    for (const s of ss) {
      const st = effStatus(seg, s);
      if (st === "open") {
        if (s.source === "engine") engineOpen++;
        else open++;
      } else if (st === "cited") cited++;
      else skipped++;
    }
    const needs = needsBy.has(i) && u.cites.length === 0;
    let mark: UnitMark = "";
    if (open) mark = "open";
    else if (needs) mark = "needs";
    else if (engineOpen && !cited) mark = "engine";
    else if (ss.length) mark = "done";
    return { open, engineOpen, cited, skipped, needs, comments: cmts.get(i) ?? 0, total: ss.length, mark };
  });
}

export interface LineMark {
  line: number;
  mark: Exclude<UnitMark, "">;
  /** open (non-engine) suggestions on this line */
  open: number;
  units: number[];
}

/** One gutter mark per line (the line a unit starts on); the highest-ranked unit state wins (renderGutter). */
export function lineMarks(units: Unit[], states: UnitState[]): LineMark[] {
  const per = new Map<number, { mark: UnitMark; open: number; units: number[] }>();
  units.forEach((u, i) => {
    const st = states[i];
    if (!st || !st.mark) return;
    const p = per.get(u.line) ?? { mark: "" as UnitMark, open: 0, units: [] };
    if (MARK_RANK[st.mark] > MARK_RANK[p.mark]) p.mark = st.mark;
    p.open += st.open;
    p.units.push(i);
    per.set(u.line, p);
  });
  return [...per.entries()].sort((a, b) => a[0] - b[0])
    .map(([line, p]) => ({ line, mark: p.mark as LineMark["mark"], open: p.open, units: p.units }));
}

/** Card order of the web UI (sortSugg): status, source, rec, verdict, confidence, rank, id. */
export function compareSuggestions(seg: SegmentResponse) {
  return (a: Suggestion, b: Suggestion): number => {
    const o = (st: string) => STATUS_ORDER[st] ?? 4;
    return o(effStatus(seg, a)) - o(effStatus(seg, b))
      || (SRC_ORDER[a.source] ?? 9) - (SRC_ORDER[b.source] ?? 9)
      || (b.rec || 0) - (a.rec || 0)
      || (VERDICT_ORDER[a.verdict ?? ""] ?? 9) - (VERDICT_ORDER[b.verdict ?? ""] ?? 9)
      || (CONF_ORDER[a.confidence ?? ""] ?? 3) - (CONF_ORDER[b.confidence ?? ""] ?? 3)
      || (a.rank || 0) - (b.rank || 0)
      || a.id - b.id;
  };
}

/** Open suggestions of unit i in card order, one per key (the first, best-ranked, wins). */
export function openSuggestions(seg: SegmentResponse, data: DataResponse, i: number): Suggestion[] {
  const ss = (byUnit(seg, data).get(i) ?? []).filter((s) => effStatus(seg, s) === "open");
  ss.sort(compareSuggestions(seg));
  const seen = new Set<string>();
  return ss.filter((s) => (seen.has(s.key) ? false : (seen.add(s.key), true)));
}

/**
 * Unit containing code-point offset `pos` (start <= pos <= end); otherwise the next unit if it starts on the same
 * line as `pos` (cursor in the indentation before a sentence). -1 if none. `lineOf(pos)` gives the 0-based line.
 */
export function unitAt(units: Unit[], pos: number, lineOf: (pos: number) => number): number {
  for (let i = 0; i < units.length; i++) {
    const u = units[i];
    if (u.start <= pos && pos <= u.end) {
      // end of one unit == start of the next: prefer the one that starts here
      return i + 1 < units.length && units[i + 1].start === pos ? i + 1 : i;
    }
    if (u.start > pos) return u.line === lineOf(pos) + 1 ? i : -1; // u.line is 1-based
  }
  return -1;
}

/** Index of the next unit (direction d = +1/-1) from `cur` that has open (non-engine) suggestions; wraps. */
export function nextOpenUnit(states: UnitState[], cur: number, d = 1): number {
  const n = states.length;
  for (let k = 1; k <= n; k++) {
    const i = (((cur < 0 ? (d > 0 ? -1 : 0) : cur) + d * k) % n + n) % n;
    if (states[i].open) return i;
  }
  return -1;
}

/** Shorten a span for a code action title. */
export function shortSpan(span: string, max = 40): string {
  const s = span.replace(/\s+/g, " ").trim();
  return s.length > max ? s.slice(0, max - 1) + "…" : s;
}
