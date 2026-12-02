/**
 * Feature B — pure view-model logic of the suggestions sidebar (same rules as static/app.js: sortSugg, groupsFor,
 * unitState, renderPanel, card, selLiveBox). No VS Code imports, unit-tested in test/unit/sidebarModel.test.ts.
 */
import type { Comment, DataResponse, Suggestion, SuggestionMap, Unit } from "../api";
import type { CardView, CommentView, GroupView, ReviewView, SelCardView, SelectionView, SentenceView } from "./sidebarProtocol";

export const SRC_ORDER: Record<string, number> = { review: 0, ideas: 1, manual: 2, live: 3, engine: 4 };
export const VERDICT_ORDER: Record<string, number> = { supports: 0, review: 1, example: 2, method: 3, background: 4,
  qualifies: 5, differs: 6, contradicts: 7, engine: 8, manual: 8 };
export const CONF_ORDER: Record<string, number> = { high: 0, medium: 1, low: 2 };
const STATUS_ORDER: Record<string, number> = { open: 0, cited: 1, skipped: 2, rejected: 3 };

export interface MS {
  s: Suggestion;
  map: SuggestionMap;
}

export const eff = (m: MS): string => m.map.st || m.s.status;
export const hiddenStatus = (st: string) => st === "skipped" || st === "rejected";

export function sortSugg(a: MS, b: MS): number {
  const o = (st: string) => STATUS_ORDER[st] ?? 4;
  const x = a.s, y = b.s;
  return o(eff(a)) - o(eff(b)) || (SRC_ORDER[x.source] ?? 9) - (SRC_ORDER[y.source] ?? 9) || (y.rec || 0) - (x.rec || 0)
    || (VERDICT_ORDER[x.verdict ?? ""] ?? 9) - (VERDICT_ORDER[y.verdict ?? ""] ?? 9)
    || (CONF_ORDER[x.confidence ?? ""] ?? 3) - (CONF_ORDER[y.confidence ?? ""] ?? 3)
    || (x.rank || 0) - (y.rank || 0) || x.id - y.id;
}

export interface Group {
  id: string;
  span: string | null;
  role: string | null;
  pos: number;
  items: MS[];
}

/** Whole-sentence block first, then one block per span (by position in the sentence). */
export function groupsFor(unitIndex: number, items: MS[]): Group[] {
  const groups = new Map<string, Group>();
  groups.set("", { id: `${unitIndex}|`, span: null, role: null, pos: -1, items: [] });
  for (const m of items.slice().sort(sortSugg)) {
    const key = m.s.span && m.map.so ? m.s.span : "";
    if (!groups.has(key))
      groups.set(key, { id: `${unitIndex}|${key}`, span: key, role: m.s.role, pos: m.map.sp ? m.map.sp[0] : 1e9, items: [] });
    groups.get(key)!.items.push(m);
  }
  return [...groups.values()].sort((a, b) => a.pos - b.pos);
}

export interface UiState {
  showSkipped: boolean;
  openEngine: ReadonlySet<string>;
}

/** Cards in the order the panel shows them (collapsed engine blocks excluded) — what nextCard/prevCard walk. */
export function visibleCards(groups: Group[], ui: UiState): MS[] {
  const out: MS[] = [];
  for (const g of groups) {
    const items = g.items.filter((m) => ui.showSkipped || !hiddenStatus(eff(m)));
    const main = items.filter((m) => m.s.source !== "engine"), engine = items.filter((m) => m.s.source === "engine");
    out.push(...main);
    if (engine.length && (ui.openEngine.has(g.id) || !main.length)) out.push(...engine);
  }
  return out;
}

/** Next card id after a move by `delta` (from nothing focused: first / last). */
export function moveFocus(order: number[], focused: number | null, delta: number): number | null {
  if (!order.length) return null;
  let k = focused === null ? -1 : order.indexOf(focused);
  k = k < 0 ? (delta > 0 ? 0 : order.length - 1) : Math.max(0, Math.min(order.length - 1, k + delta));
  return order[k];
}

/** After citing/skipping card `afterId`: the next open card after it, else the first open card, else null. */
export function nextOpen(cards: MS[], afterId: number): number | null {
  const k = cards.findIndex((m) => m.s.id === afterId);
  for (let j = k + 1; j < cards.length; j++) if (eff(cards[j]) === "open") return cards[j].s.id;
  for (let j = 0; j < cards.length; j++) if (eff(cards[j]) === "open" && cards[j].s.id !== afterId) return cards[j].s.id;
  return null;
}

/** Toggle `key` in the tick order list (returns a new list). */
export function toggleTick(ticked: string[], key: string): string[] {
  return ticked.includes(key) ? ticked.filter((k) => k !== key) : [...ticked, key];
}

/** Ticked keys that belong to a block, in tick order. */
export function groupTicked(g: Group, ticked: string[]): string[] {
  const keys = new Set(g.items.map((m) => m.s.key));
  return ticked.filter((k) => keys.has(k));
}

/** selection (tex) -> plain span text as the sentence panel shows it (app.js selPlain). */
export function selPlain(s: string): string {
  return s.replace(/~?\\cite[a-z]*\*?(\[[^\]]*\])*\{[^}]*\}/g, "").replace(/\\[a-zA-Z]+\*?\{([^}]*)\}/g, "$1")
    .replace(/[{}$\\]/g, "").replace(/~/g, " ").replace(/\s+/g, " ").trim();
}

/** The selection text sent to /api/live/selection, or undefined when too short (< 2 words). */
export function selectionQuery(raw: string): string | undefined {
  const sp = raw.replace(/\s+/g, " ").trim().slice(0, 300);
  return sp.split(" ").filter(Boolean).length >= 2 ? sp : undefined;
}

/** "A, B, C" or "A et al." from a JSON author list (selection results), else the string itself. */
export function authorsText(a: unknown): string {
  if (typeof a !== "string") return "";
  try {
    const l = JSON.parse(a || "[]");
    if (Array.isArray(l)) return l.length > 3 ? `${l[0]} et al.` : l.join(", ");
  } catch {
    /* plain */
  }
  return a;
}

// ------------------------------------------------------------------------------------------------ selection box

export interface SelResult {
  key: string;
  title?: string;
  authors?: string;
  year?: number;
  venue?: string;
  doi?: string;
  match?: string;
  in_bib?: boolean;
  has_pdf?: boolean;
  p_support?: number | null;
  assessment?: string;
  passages?: { text: string; page?: number | null; kind?: string }[];
  [k: string]: unknown;
}

export interface SelLive {
  seq: number;
  uri: string;
  anchor: string;
  text: string;
  /**
   * right after the selection, as (UTF-16 document offset, document version): Cite after selection inserts here, then
   * after the last cite. Moved through later edits (docChanges) before use, so edits elsewhere do not misplace it.
   */
  end: { offset: number; version: number };
  status: "loading" | "done" | "error";
  error?: string;
  results: SelResult[];
  mode?: string;
  judged?: boolean;
  ms?: number;
  ticked: string[];
}

export function selectionView(L: SelLive, cites: string[], bibKeys?: ReadonlySet<string>): SelectionView {
  const cited = new Set(cites);
  const results: SelCardView[] = L.results.map((r, k) => {
    const p = r.passages && r.passages[0];
    const ps = typeof r.p_support === "number" ? r.p_support : null;
    return {
      k, key: r.key, inBib: bibKeys ? bibKeys.has(r.key) : !!r.in_bib, pSupport: ps, assessment: r.assessment ?? null,
      pClass: ps === null ? "" : ps >= 0.8 ? "v-supports" : ps >= 0.6 ? "v-review" : "v-background",
      match: r.match && r.match !== "text" ? r.match : null, citedHere: cited.has(r.key), title: r.title || "",
      meta: [authorsText(r.authors), r.year, r.venue].filter(Boolean).join(" · "),
      passage: p ? p.text.slice(0, 420) + (p.text.length > 420 ? "…" : "") : null, passageKind: p?.kind ?? null,
      page: p?.page ?? null, hasPdf: !!r.has_pdf, doi: r.doi ?? null, tick: L.ticked.indexOf(r.key) + 1,
    };
  });
  return { text: L.text, status: L.status, error: L.error ?? null, mode: L.mode ?? null, judged: !!L.judged,
    ms: L.ms ?? null, ticked: L.ticked.slice(), results };
}

// ------------------------------------------------------------------------------------------------ sentence view

export interface ViewInput {
  file: string;
  unitIndex: number;
  unit: Unit;
  anchor: string;
  suggestions: MS[];
  /** notes/comments/sentence notes/bib keys of the file (undefined while loading) */
  data?: Pick<DataResponse, "notes" | "comments" | "sentence_notes" | "bib_keys">;
  /** segment anchors (norm -> unit index) to place notes/comments whose anchor was re-mapped */
  anchors?: Record<string, number | null>;
  total?: number | null;
  ticked: string[];
  ui: UiState;
  focused: number | null;
  selection?: SelLive;
  liveStatus?: string;
}

const commentView = (c: Comment): CommentView => ({ id: c.id, status: c.status, text: c.text,
  span: c.span && !c.feedback_id ? c.span : null, reply: c.reply, replyBy: c.reply_by });

export function buildView(inp: ViewInput): SentenceView {
  const { unit: u, unitIndex: i, ui } = inp;
  const here = (a: string) => (inp.anchors && a in inp.anchors ? inp.anchors[a] === i : a === inp.anchor);
  const bib = inp.data ? new Set(inp.data.bib_keys) : undefined;
  const groups = groupsFor(i, inp.suggestions);
  const ticked = inp.ticked;

  let open = 0, engine = 0, cited = 0, hidden = 0;
  for (const m of inp.suggestions) {
    const st = eff(m);
    if (st === "open") (m.s.source === "engine" ? engine++ : open++);
    else if (st === "cited") cited++;
    if (hiddenStatus(st)) hidden++;
  }

  const notes = inp.data?.notes ?? [], comments = inp.data?.comments ?? [];
  const card = (m: MS, compact: boolean): CardView => {
    const s = m.s, st = eff(m);
    return {
      id: s.id, key: s.key, status: st, compact, inBib: bib ? bib.has(s.key) : s.in_bib, staged: !!s.staged,
      placeholder: !!s.placeholder, verdict: s.verdict, qual: s.qual, confidence: s.confidence, source: s.source,
      sourceDetail: s.source_detail, rec: !!s.rec, spanOk: !!(s.span && m.map.so), spanLost: !!(s.span && !m.map.so),
      span: s.span, spanAt: m.map.so && m.map.sp ? m.map.sp[0] : null, role: s.role, title: s.title,
      meta: [s.authors, s.year, s.venue].filter(Boolean).join(" · "), reasoning: s.reasoning, quote: s.quote,
      page: s.page, quoteCheck: s.quote_check, hasPdf: !!s.has_pdf, doi: s.doi, arxiv: s.arxiv,
      tick: ticked.indexOf(s.key) + 1,
      notes: notes.filter((n) => n.suggestion_id === s.id).map((n) => ({ id: n.id, text: n.text })),
      comments: comments.filter((c) => c.suggestion_id === s.id).map(commentView),
    };
  };

  const anySpan = groups.some((g) => g.span);
  const gviews: GroupView[] = [];
  for (const g of groups) {
    const items = g.items.filter((m) => ui.showSkipped || !hiddenStatus(eff(m)));
    const main = items.filter((m) => m.s.source !== "engine"), eng = items.filter((m) => m.s.source === "engine");
    if (!main.length && !eng.length) continue;
    gviews.push({
      id: g.id, span: g.span || null, role: g.role, header: g.span ? "span" : anySpan ? "whole" : "none",
      count: main.length + eng.length, ticked: groupTicked(g, ticked), main: main.map((m) => card(m, false)),
      engine: eng.map((m) => card(m, true)), engineOpen: ui.openEngine.has(g.id) || !main.length,
    });
  }

  const spans: [number, number][] = [];
  let k = 0;
  const raw = groups.filter((g) => g.span).map((g) => g.items[0].map.sp).filter((x): x is [number, number] => !!x);
  for (const [a, b] of raw.sort((x, y) => x[0] - y[0])) {
    if (a < k) continue;
    spans.push([a, b]);
    k = b;
  }

  const reviews: ReviewView[] = (inp.data?.sentence_notes ?? []).filter((n) => here(n.anchor)).map((n) => ({
    label: !n.needs_citation ? "Review · no citation needed" : u.cites.length ? "Review · needed a citation · cited ✓"
      : "Review · needs citation",
    note: n.note, needs: !!n.needs_citation && !u.cites.length,
  }));

  const focusedMs = inp.focused === null ? undefined : inp.suggestions.find((m) => m.s.id === inp.focused);
  let emptyText: string | null = null;
  if (!gviews.length) {
    const live = inp.liveStatus;
    emptyText = (inp.suggestions.length ? "All suggestions handled (toggle “Show skipped”)." : "No suggestions for this sentence.")
      + " " + (live === "ready" || live === "busy" ? "Live retrieval runs for new sentences with ≥ 6 words."
        : live === "off" ? "Live suggestions are off." : "Live suggestions offline.")
      + " Use Search Reference Pool to find papers.";
  }

  return {
    file: inp.file, unitIndex: i, total: inp.total ?? null, line: u.line, section: u.section || "", kind: u.kind,
    plain: u.plain, spans, hotSpan: focusedMs && focusedMs.map.so && focusedMs.map.sp ? focusedMs.map.sp[0] : null,
    cites: u.cites.map((key) => ({ key, inBib: bib ? bib.has(key) : true })), reviews,
    notes: notes.filter((n) => !n.suggestion_id && here(n.anchor)).map((n) => ({ id: n.id, text: n.text })),
    comments: comments.filter((c) => here(c.anchor) && !c.suggestion_id && !c.feedback_id).map(commentView),
    stats: { open, cited, engine, hidden }, showSkipped: ui.showSkipped, ticked: ticked.slice(), anySpan,
    groups: gviews, focused: inp.focused, emptyText,
    selection: inp.selection && inp.selection.anchor === inp.anchor ? selectionView(inp.selection, u.cites, bib) : null,
  };
}
