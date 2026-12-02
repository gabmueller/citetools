/**
 * Feature B — the one place where the suggestions webview <-> extension protocol is typed.
 *
 * The extension (src/features/sidebar.ts) owns all state (current sentence, focused card, ticks, show-skipped,
 * open engine blocks, the selection box) and sends a finished view model (SentenceView) to the webview. The
 * webview (media/sidebar/main.js, plain JS checked against these types via JSDoc, see media/sidebar/tsconfig.json)
 * only renders it and posts user actions back. No VS Code imports: also used by unit tests and the sample builder
 * of the browser test.
 */

// ------------------------------------------------------------------------------------------------ view model

export interface NoteView {
  id: number;
  text: string;
}

export interface CommentView {
  id: number;
  status: string;
  text: string;
  span: string | null;
  reply: string | null;
  replyBy: string | null;
}

export interface CardView {
  id: number;
  key: string;
  /** effective status (cited when the key is in the sentence's \cite) */
  status: string;
  /** engine candidate (shown compact, behind "more (engine)") */
  compact: boolean;
  inBib: boolean;
  staged: boolean;
  placeholder: boolean;
  verdict: string | null;
  qual: string | null;
  confidence: string | null;
  source: string;
  sourceDetail: string | null;
  rec: boolean;
  /** span found in the sentence (After span available) */
  spanOk: boolean;
  /** card has a span that is no longer in the sentence */
  spanLost: boolean;
  span: string | null;
  /** start of the span in unit.plain (matches SentenceView.spans) */
  spanAt: number | null;
  role: string | null;
  title: string | null;
  /** authors · year · venue */
  meta: string;
  reasoning: string | null;
  quote: string | null;
  page: number | null;
  quoteCheck: string | null;
  hasPdf: boolean;
  doi: string | null;
  arxiv: string | null;
  /** 0 = not ticked, else 1-based position in the tick order */
  tick: number;
  notes: NoteView[];
  comments: CommentView[];
}

export interface GroupView {
  /** stable id of the block: "<unitIndex>|<span>" */
  id: string;
  span: string | null;
  role: string | null;
  /** header: "span" (span block), "whole" (whole-sentence block when there are span blocks), "none" */
  header: "span" | "whole" | "none";
  count: number;
  /** ticked keys of this block, in tick order (block button "Cite N ticked after this span / at the end") */
  ticked: string[];
  main: CardView[];
  engine: CardView[];
  engineOpen: boolean;
}

export interface ReviewView {
  label: string;
  note: string;
  /** needs a citation and has none yet (highlighted) */
  needs: boolean;
}

export interface SelCardView {
  /** index into the selection results (selAdd) */
  k: number;
  key: string;
  inBib: boolean;
  pSupport: number | null;
  assessment: string | null;
  /** v-supports | v-review | v-background | "" */
  pClass: string;
  match: string | null;
  citedHere: boolean;
  title: string;
  meta: string;
  passage: string | null;
  passageKind: string | null;
  page: number | null;
  hasPdf: boolean;
  doi: string | null;
  tick: number;
}

export interface SelectionView {
  text: string;
  status: "loading" | "done" | "error";
  error: string | null;
  mode: string | null;
  judged: boolean;
  ms: number | null;
  ticked: string[];
  results: SelCardView[];
}

export interface SentenceView {
  file: string;
  unitIndex: number;
  /** number of units in the document, when known */
  total: number | null;
  /** 1-based line of the sentence start */
  line: number;
  section: string;
  kind: string;
  plain: string;
  /** suggestion spans [a, b) in plain as UTF-16 indices (plain.slice; non-overlapping, first wins) */
  spans: [number, number][];
  /** spanAt of the focused card (that mark is highlighted) */
  hotSpan: number | null;
  cites: { key: string; inBib: boolean }[];
  reviews: ReviewView[];
  notes: NoteView[];
  comments: CommentView[];
  stats: { open: number; cited: number; engine: number; hidden: number };
  showSkipped: boolean;
  /** ticked keys of the sentence, in tick order */
  ticked: string[];
  anySpan: boolean;
  groups: GroupView[];
  focused: number | null;
  /** shown instead of cards when no group has visible cards */
  emptyText: string | null;
  selection: SelectionView | null;
}

// ------------------------------------------------------------------------------------------------ messages

export type CiteWhere = "end" | "span" | "cursor";

/** extension -> webview */
export type ToWebview =
  | {
      type: "render";
      view: SentenceView | null;
      /** text shown when view is null */
      empty: string;
      /** keep the scroll position (same sentence re-rendered) */
      keepScroll: boolean;
      /** scroll this card into view */
      reveal: number | null;
    };

/** webview -> extension */
export type FromWebview =
  | { type: "ready" }
  /** sent after every render: ids of the rendered cards in DOM order, keys of selection cards (test hook) */
  | { type: "rendered"; cards: number[]; selCards: string[]; focused: number | null; empty: boolean }
  | { type: "cite"; id: number; where: CiteWhere }
  | { type: "status"; id: number; status: "skipped" | "rejected" | "open" }
  | { type: "tick"; id: number }
  | { type: "focus"; id: number }
  | { type: "move"; delta: 1 | -1 }
  /** span click in the sentence text: focus the first card of that span */
  | { type: "focusSpan"; spanAt: number }
  /** block header button: cite the cards ticked in this block (after its span / at the end) */
  | { type: "citeGroup"; group: string }
  /** toolbar: cite all ticked cards of the sentence */
  | { type: "citeTicked"; where: CiteWhere }
  | { type: "clearTicks" }
  | { type: "toggleSkipped" }
  | { type: "toggleEngine"; group: string }
  | { type: "openPdf"; key: string; page: number | null }
  | { type: "openLink"; url: string }
  | { type: "selTick"; key: string }
  | { type: "selCite"; key: string }
  | { type: "selCiteTicked" }
  | { type: "selAdd"; k: number }
  | { type: "selClose" };

export const FROM_WEBVIEW_TYPES = ["ready", "rendered", "cite", "status", "tick", "focus", "move", "focusSpan",
  "citeGroup", "citeTicked", "clearTicks", "toggleSkipped", "toggleEngine", "openPdf", "openLink", "selTick",
  "selCite", "selCiteTicked", "selAdd", "selClose"] as const;

export function isFromWebview(m: unknown): m is FromWebview {
  return !!m && typeof m === "object" && (FROM_WEBVIEW_TYPES as readonly string[]).includes((m as { type: string }).type);
}
