/**
 * Typed JSON client for the citeditor server (citeditor/citeditor/server.py in the citetools repository).
 *
 * Offsets in responses (Unit.start/end, edits {from,to}, sr ranges) are Python string indices = Unicode
 * code points into the text that was sent. Convert with src/offsets.ts before document.positionAt().
 *
 * No VS Code imports here: the client is unit-testable in plain node.
 */

export class ApiError extends Error {
  constructor(public readonly status: number, public readonly path: string, public readonly body: unknown) {
    super(`citeditor ${path}: HTTP ${status} ${ApiError.detail(body)}`);
  }
  static detail(body: unknown): string {
    if (body && typeof body === "object" && "detail" in body) return String((body as { detail: unknown }).detail);
    if (body && typeof body === "object" && "error" in body) return String((body as { error: unknown }).error);
    return typeof body === "string" ? body.slice(0, 200) : "";
  }
}

// ------------------------------------------------------------------------------------------------ shapes

export interface LiveStatus {
  status: string; // off | ready | busy | loading | error | ...
  queue: number;
  done: number;
  busy: string | boolean;
  error: string;
}

export interface StateResponse {
  version: number;
  live: LiveStatus;
}

export interface FileInfo {
  name: string;
  chapter: number | null;
  imported: boolean;
}

export interface FilesResponse {
  files: FileInfo[];
  tex_root: string;
  bib: string;
}

export interface FileResponse {
  name: string;
  text: string;
  hash: string;
}

/** One segmentation unit (segment.Unit.public()). start/end are code-point offsets into the sent text. */
export interface Unit {
  idx: number;
  start: number;
  end: number;
  line: number; // 1-based line of start (segment.py: bisect over line starts), as the web UI sends it back
  line_end: number;
  section: string;
  kind: "sentence" | "item" | "caption" | "heading" | string;
  plain: string;
  norm: string; // the anchor
  cites: string[];
  words: number;
}

export type SuggestionStatus = "open" | "cited" | "skipped" | "rejected" | string;

/**
 * Per-suggestion mapping in a segment response (server.App.compute).
 * u = unit index or null (orphaned); st = effective status (cited if the key is in the unit's \cite);
 * so = span found; sp = [a,b) in unit.plain; sr = [a,b) raw code-point range of the span in the text.
 */
export interface SuggestionMap {
  u: number | null;
  st: SuggestionStatus;
  so?: boolean;
  sp?: [number, number];
  sr?: [number, number];
}

export interface FeedbackMap {
  u: number | null;
  general?: boolean;
  so?: boolean;
  sp?: [number, number];
  sr?: [number, number];
}

export interface SegmentResponse {
  units: Unit[];
  /** anchor (norm) -> unit index or null */
  anchors: Record<string, number | null>;
  /** suggestion id (as string key) -> mapping */
  suggestions: Record<string, SuggestionMap>;
  feedback: Record<string, FeedbackMap>;
  fuzzy: string[];
  version: number;
  live: LiveStatus;
}

/** A suggestion row (store.suggestions) as /api/data returns it. */
export interface Suggestion {
  id: number;
  chapter_file: string;
  anchor: string;
  anchor_line_hint: number | null;
  span: string | null;
  key: string;
  title: string | null;
  authors: string | null;
  year: number | null;
  venue: string | null;
  doi: string | null;
  arxiv: string | null;
  in_pool: number | null;
  verdict: string | null;
  qual: string | null;
  confidence: string | null;
  reasoning: string | null;
  quote: string | null;
  page: number | null;
  quote_check: string | null;
  source: "review" | "ideas" | "manual" | "live" | "engine" | string;
  source_detail: string | null;
  status: SuggestionStatus;
  created: string | null;
  updated: string | null;
  rec: number | null;
  role: string | null;
  placeholder: number | null;
  rank: number | null;
  orig_key: string | null;
  in_bib: boolean;
  staged: boolean;
  has_pdf: boolean;
}

export interface Note {
  id: number;
  suggestion_id: number | null;
  chapter_file: string;
  anchor: string;
  text: string;
  created: string;
  updated: string;
}

export interface Comment {
  id: number;
  chapter_file: string;
  anchor: string;
  line_hint: number | null;
  span: string | null;
  suggestion_id: number | null;
  text: string;
  status: "open" | "answered" | "resolved" | string;
  created: string;
  reply: string | null;
  reply_by: string | null;
  replied: string | null;
  feedback_id?: number | null;
  [k: string]: unknown;
}

export interface SentenceNote {
  id: number;
  chapter_file: string;
  anchor: string;
  line_hint: number | null;
  source: string;
  needs_citation: number | null;
  note: string;
  orig_key: string;
}

/** Supervisor feedback item (feedback.public); loosely typed, see citeditor/feedback.py. */
export interface FeedbackItem {
  id: number;
  [k: string]: unknown;
}

export interface DataResponse {
  version: number;
  suggestions: Suggestion[];
  notes: Note[];
  comments: Comment[];
  sentence_notes: SentenceNote[];
  feedback: FeedbackItem[];
  bib_keys: string[];
}

/** A text edit in code-point offsets of the sent text. */
export interface Edit {
  from: number;
  to: number;
  text: string;
}

export type CiteMode = "end" | "span" | "cursor";

export interface CiteRequest {
  name: string;
  text: string;
  keys: string[];
  anchor?: string;
  start?: number; // code points
  mode?: CiteMode;
  span?: string;
  cursor?: number; // code points (mode = cursor)
}

export interface CiteResponse {
  /** null when the keys are already in the \cite at that place (nothing to insert) */
  edit: Edit | null;
  unit: number | null;
}

export interface SearchResult {
  key: string;
  title?: string;
  authors?: string;
  year?: number;
  venue?: string;
  doi?: string;
  arxiv?: string;
  quote?: string;
  page?: number;
  score?: number;
  match?: string;
  is_review?: boolean;
  in_bib: boolean;
  has_pdf: boolean;
  [k: string]: unknown;
}

export interface SearchResponse {
  results: SearchResult[];
  mode: string;
}

export interface SelectionResponse {
  results: (SearchResult & { p_support?: number | null })[];
  [k: string]: unknown;
}

export interface BibEntryResponse {
  key: string;
  in_bib: boolean;
  staged: boolean;
  bibtex: string | null;
  origin: string | null;
}

export interface BibAddMissingResult {
  added: { key: string; [k: string]: unknown }[];
  missing: string[];
  removed_chars?: Record<string, unknown>;
  /** a cited key whose paper is already in the bib under another key */
  same_as?: Record<string, string> | string | null;
  error?: string;
  [k: string]: unknown;
}

export interface PastePreviewItem {
  key: string;
  entry: string;
  pool_key?: string | null;
  duplicate_of?: string | null;
  [k: string]: unknown;
}

export interface ImportResponse {
  inserted: number;
  updated: number;
}

// ------------------------------------------------------------------------------------------------ client

export class ApiClient {
  /** e.g. http://127.0.0.1:8765 ; changes when the server restarts on another port. */
  constructor(public baseUrl: string = "") {}

  get ready(): boolean {
    return !!this.baseUrl;
  }

  /** Generic request; features may call endpoints not wrapped below. */
  async request<T>(method: "GET" | "POST" | "PUT" | "DELETE", path: string, body?: unknown,
                   opts: { timeoutMs?: number; signal?: AbortSignal } = {}): Promise<T> {
    if (!this.baseUrl) throw new Error("citeditor server is not running");
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), opts.timeoutMs ?? 60000);
    opts.signal?.addEventListener("abort", () => ctrl.abort());
    try {
      const r = await fetch(this.baseUrl + path, {
        method,
        headers: body === undefined ? undefined : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: ctrl.signal,
      });
      const txt = await r.text();
      let data: unknown = txt;
      try {
        data = txt ? JSON.parse(txt) : null;
      } catch {
        /* keep text */
      }
      if (!r.ok) throw new ApiError(r.status, path, data);
      return data as T;
    } finally {
      clearTimeout(timer);
    }
  }

  get<T>(path: string, opts?: { timeoutMs?: number; signal?: AbortSignal }) {
    return this.request<T>("GET", path, undefined, opts);
  }
  post<T>(path: string, body: unknown = {}, opts?: { timeoutMs?: number; signal?: AbortSignal }) {
    return this.request<T>("POST", path, body, opts);
  }

  // ---- files / state
  state(timeoutMs = 5000) {
    return this.get<StateResponse>("/api/state", { timeoutMs });
  }
  files() {
    return this.get<FilesResponse>("/api/files");
  }
  /** Reads from disk on the server side. */
  file(name: string) {
    return this.get<FileResponse>(`/api/file?name=${encodeURIComponent(name)}`);
  }
  filestat(name: string) {
    return this.get<{ name: string; hash: string }>(`/api/filestat?name=${encodeURIComponent(name)}`);
  }

  // ---- segmentation + data
  /** Segment the (unsaved) buffer text; also re-anchors stored suggestions and queues live retrieval. */
  segment(name: string, text: string, signal?: AbortSignal) {
    return this.post<SegmentResponse>("/api/segment", { name, text }, { signal });
  }
  data(name: string) {
    return this.get<DataResponse>(`/api/data?name=${encodeURIComponent(name)}`);
  }

  // ---- citing (returns an edit; the server writes nothing)
  cite(req: CiteRequest) {
    return this.post<CiteResponse>("/api/cite", req);
  }

  // ---- suggestions
  setStatus(sid: number, status: SuggestionStatus) {
    return this.post<{ ok: boolean; version: number }>(`/api/suggestions/${sid}/status`, { status });
  }
  reanchor(sid: number, anchor: string, line?: number) {
    return this.post<{ ok: boolean }>(`/api/suggestions/${sid}/reanchor`, { anchor, line });
  }
  addSuggestion(body: { name: string; anchor: string; line?: number; span?: string | null; query?: string;
                        result: Partial<SearchResult> & { key: string } }) {
    return this.post<{ ok: boolean; id: number; duplicate?: boolean; source?: string; status?: string }>(
      "/api/suggestions", body);
  }

  // ---- notes / comments
  addNote(name: string, anchor: string, text: string, suggestionId?: number | null) {
    return this.post<{ ok: boolean; id: number }>("/api/notes", { name, anchor, text, suggestion_id: suggestionId ?? null });
  }
  editNote(nid: number, text: string) {
    return this.request<{ ok: boolean }>("PUT", `/api/notes/${nid}`, { text });
  }
  deleteNote(nid: number) {
    return this.request<{ ok: boolean }>("DELETE", `/api/notes/${nid}`);
  }
  comments(name?: string, onlyOpen = false) {
    const q = new URLSearchParams();
    if (name) q.set("name", name);
    if (onlyOpen) q.set("only_open", "true");
    return this.get<{ comments: Comment[] }>(`/api/comments${q.toString() ? "?" + q : ""}`);
  }
  addComment(body: { name: string; anchor: string; text: string; line?: number; span?: string | null;
                     suggestion_id?: number | null }) {
    return this.post<{ ok: boolean; id: number }>("/api/comments", body);
  }
  setCommentStatus(cid: number, status: string) {
    return this.post<{ ok: boolean }>(`/api/comments/${cid}/status`, { status });
  }
  deleteComment(cid: number) {
    return this.request<{ ok: boolean }>("DELETE", `/api/comments/${cid}`);
  }

  // ---- feedback
  feedback(name?: string) {
    return this.get<{ items: FeedbackItem[]; counts: unknown; reviewers: string[]; chapters: unknown[]; categories: string[] }>(
      `/api/feedback${name ? "?name=" + encodeURIComponent(name) : ""}`);
  }
  setFeedbackStatus(fid: number, status: string) {
    return this.post<{ ok: boolean; version: number; item: FeedbackItem }>(`/api/feedback/${fid}/status`, { status });
  }

  // ---- search / live
  search(q: string, k = 12) {
    return this.get<SearchResponse>(`/api/search?q=${encodeURIComponent(q)}&k=${k}`);
  }
  liveSelection(selection: string, sentence: string, k = 8, signal?: AbortSignal) {
    return this.post<SelectionResponse>("/api/live/selection", { selection, sentence, k }, { signal, timeoutMs: 120000 });
  }
  liveStatus() {
    return this.get<LiveStatus>("/api/live/status");
  }
  reimport() {
    return this.post<ImportResponse>("/api/import", {}, { timeoutMs: 300000 });
  }

  // ---- bib
  bibEntry(key: string, sid?: number) {
    return this.get<BibEntryResponse>(`/api/bib/${encodeURIComponent(key)}${sid ? "?sid=" + sid : ""}`);
  }
  bibStage(key: string, sid?: number) {
    return this.post<{ result: string }>("/api/bib/stage", { key, sid });
  }
  bibAppend(key: string, sid?: number) {
    return this.post<{ result: string }>("/api/bib/append", { key, sid, confirm: true });
  }
  bibPastePreview(text: string) {
    return this.post<{ items: PastePreviewItem[] }>("/api/bib/paste/preview", { text });
  }
  bibPasteAdd(items: { key: string; entry: string; pool_key?: string | null }[]) {
    return this.post<{ added: string[]; [k: string]: unknown }>("/api/bib/paste/add", { items });
  }
  /**
   * Bib-only save hook: append bib entries for keys cited in `text` that no thesis bib has (never writes .tex).
   * POST /api/bib/add-missing {name?, text} -> BibAddMissingResult (wraps App.add_missing_bib; statuses and anchors
   * are not touched, so `text` may be a fragment like "\\cite{Key}"). The save hook uses /api/bib/sync instead.
   * Do NOT use /api/save from the extension: it writes the .tex file.
   */
  bibAddMissing(text: string, name?: string) {
    return this.post<BibAddMissingResult>("/api/bib/add-missing", { name, text }, { timeoutMs: 120000 });
  }
}
