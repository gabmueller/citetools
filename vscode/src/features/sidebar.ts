/**
 * Feature B — suggestions sidebar: webview view "citeditor.suggestions" (activity-bar container "citeditor").
 *
 * Shows the sentence the editor cursor is in (state.onDidChangeCurrent, published by feature A) like the web UI's
 * Sentence tab: sentence text with spans, review notes, notes/comments, cards grouped by span (whole sentence
 * first, engine candidates collapsed), badges, quote + page, PDF/DOI/arXiv links, Cite at end / After span / At
 * cursor / Skip / Reject, ticks with per-block "Cite N ticked after this span / at the end" (ticks persisted per
 * sentence in workspaceState), and the live Selection box (/api/live/selection) when >= 2 words of the sentence
 * are selected in the editor.
 *
 * All state lives here (SidebarController); the webview (media/sidebar/main.js) renders the SentenceView it is
 * sent and posts actions back (protocol: ./sidebarProtocol.ts). Cites are edits from /api/cite applied with a
 * WorkspaceEdit (the server never writes the .tex; VS Code saves).
 *
 * Tests reach the controller through the internal command "citeditor._sidebar" (not contributed in package.json).
 */
import * as vscode from "vscode";
import type { DataResponse, Suggestion } from "../api";
import { Deps } from "../deps";
import { currentOffset, DocMark, markAt } from "../docChanges";
import { OffsetMap } from "../offsets";
import { CurrentSentence, rangeOf } from "../state";
import {
  buildView, groupsFor, groupTicked, moveFocus, MS, nextOpen, selectionQuery, SelLive, selPlain, SelResult,
  toggleTick, visibleCards,
} from "./sidebarModel";
import { CiteWhere, FromWebview, isFromWebview, ToWebview } from "./sidebarProtocol";

export const VIEW_ID = "citeditor.suggestions";
export const COMMANDS = ["citeditor.focusSuggestions", "citeditor.nextCard", "citeditor.prevCard",
  "citeditor.citeFocusedAtEnd", "citeditor.citeSelectedAtCursor", "citeditor.skipCard", "citeditor.rejectCard",
  "citeditor.toggleSelectCard", "citeditor.showOrphaned"];
/** internal: returns the SidebarController (integration tests) */
export const TEST_COMMAND = "citeditor._sidebar";

const TICKS_KEY = "citeditor.ticks.v1";
const SEL_DELAY = 700;
const DOI_RE = /^https:\/\/(doi\.org|arxiv\.org)\//;

export class SidebarController implements vscode.WebviewViewProvider, vscode.Disposable {
  view: vscode.WebviewView | undefined;
  current: CurrentSentence | undefined;
  /** /api/data of the current file (fresher statuses than the analysis A published; notes, comments, bib keys) */
  data: DataResponse | undefined;
  dataFile: string | undefined;
  focused: number | null = null;
  showSkipped = false;
  readonly openEngine = new Set<string>();
  sel: SelLive | undefined;
  /**
   * keys cited from the panel in the current sentence before the re-segmentation shows them in unit.cites. Only
   * valid while the document is still at `localCitedVersion` (the version right after the cite) and not yet
   * re-segmented: any later edit (undo, typing) or a fresh segmentation makes unit.cites the only truth.
   */
  readonly localCited = new Set<string>();
  localCitedVersion = -1;

  // ---- test hooks
  /** every message posted to the webview (bounded) */
  readonly posted: ToWebview[] = [];
  /** every message the webview posted (bounded) */
  readonly received: FromWebview[] = [];
  /** the webview's last "rendered" report */
  rendered: Extract<FromWebview, { type: "rendered" }> | undefined;
  /** how links are opened (replaced in tests) */
  openExternal: (uri: vscode.Uri) => Thenable<boolean> = (uri) => vscode.env.openExternal(uri);
  resolveCount = 0;

  private readonly _onDidReceive = new vscode.EventEmitter<FromWebview>();
  readonly onDidReceive = this._onDidReceive.event;
  private readonly _onDidRender = new vscode.EventEmitter<ToWebview>();
  readonly onDidRender = this._onDidRender.event;

  private lastMsg: ToWebview | undefined;
  private selSeq = 0;
  private selTimer: NodeJS.Timeout | undefined;
  private dataSeq = 0;
  private readonly lastCursor = new Map<string, vscode.Position>();
  private readonly disposables: vscode.Disposable[] = [];
  private readonly spanDeco = vscode.window.createTextEditorDecorationType({
    backgroundColor: new vscode.ThemeColor("editor.findMatchHighlightBackground"),
    borderRadius: "2px",
  });

  constructor(private readonly ctx: vscode.ExtensionContext, private readonly deps: Deps) {
    const st = deps.state;
    this.disposables.push(
      this._onDidReceive, this._onDidRender, this.spanDeco,
      st.onDidChangeCurrent((c) => this.setCurrent(c)),
      st.onDidChangeAnalysis((a) => {
        if (this.current && a.uri.toString() === this.current.uri.toString() && a.file === this.current.file
            && (!this.data || a.data.version >= this.data.version)) {
          this.data = a.data;
          this.dataFile = a.file;
          this.render({ keepScroll: true });
        }
      }),
      st.onDidChangeVersion(() => void this.refreshData()),
      st.onDidChangeServer((s) => {
        if (s === "ready") void this.refreshData();
        else this.render({ keepScroll: true });
      }),
      vscode.window.onDidChangeTextEditorSelection((e) => this.onSelection(e)),
    );
    if (st.current) this.setCurrent(st.current);
  }

  dispose(): void {
    if (this.selTimer) clearTimeout(this.selTimer);
    for (const d of this.disposables) d.dispose();
  }

  // ------------------------------------------------------------------------------------------ webview

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    this.resolveCount++;
    const media = vscode.Uri.joinPath(this.ctx.extensionUri, "media", "sidebar");
    view.webview.options = { enableScripts: true, localResourceRoots: [media] };
    view.webview.html = this.html(view.webview, media);
    view.webview.onDidReceiveMessage((m) => void this.handle(m));
    view.onDidChangeVisibility(() => view.visible && this.repost());
    view.onDidDispose(() => {
      if (this.view === view) this.view = undefined;
    });
  }

  private html(webview: vscode.Webview, media: vscode.Uri): string {
    const nonce = Array.from({ length: 32 }, () => Math.floor(Math.random() * 36).toString(36)).join("");
    const css = webview.asWebviewUri(vscode.Uri.joinPath(media, "main.css"));
    const js = webview.asWebviewUri(vscode.Uri.joinPath(media, "main.js"));
    const csp = `default-src 'none'; style-src ${webview.cspSource}; img-src ${webview.cspSource} data:; `
      + `font-src ${webview.cspSource}; script-src 'nonce-${nonce}';`;
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link href="${css}" rel="stylesheet">
<title>citeditor suggestions</title>
</head>
<body>
<div id="root" tabindex="0"><div class="empty">Loading…</div></div>
<script nonce="${nonce}" src="${js}"></script>
</body>
</html>`;
  }

  private repost(): void {
    if (this.view && this.lastMsg) void this.view.webview.postMessage(this.lastMsg);
  }

  private post(msg: ToWebview): void {
    this.lastMsg = msg;
    this.posted.push(msg);
    if (this.posted.length > 200) this.posted.splice(0, this.posted.length - 200);
    if (this.view) void this.view.webview.postMessage(msg);
    this._onDidRender.fire(msg);
  }

  // ------------------------------------------------------------------------------------------ model

  private ticksAll(): Record<string, string[]> {
    return this.ctx.workspaceState.get<Record<string, string[]>>(TICKS_KEY, {}) ?? {};
  }
  private tickKey(c = this.current): string {
    return c ? `${c.file}\u0001${c.anchor}` : "";
  }
  get ticked(): string[] {
    return this.current ? this.ticksAll()[this.tickKey()] ?? [] : [];
  }
  async setTicked(keys: string[]): Promise<void> {
    if (!this.current) return;
    const all = { ...this.ticksAll() };
    if (keys.length) all[this.tickKey()] = keys;
    else delete all[this.tickKey()];
    await this.ctx.workspaceState.update(TICKS_KEY, all);
  }

  /** Panel cites not yet visible in the segmentation (see localCited); empty once stale. */
  pendingCites(): Set<string> {
    const c = this.current;
    if (!c || !this.localCited.size) return new Set();
    const doc = vscode.workspace.textDocuments.find((d) => d.uri.toString() === c.uri.toString());
    const a = this.deps.state.getAnalysis(c.uri);
    if (!doc || doc.version !== this.localCitedVersion || (a && a.docVersion >= this.localCitedVersion)) {
      this.localCited.clear();
      return new Set();
    }
    return new Set(this.localCited);
  }

  /** Suggestions of the current sentence with the freshest statuses (own /api/data) and panel cites applied. */
  suggestions(): MS[] {
    const c = this.current;
    if (!c) return [];
    const pending = this.pendingCites();
    const fresh = new Map<number, Suggestion>();
    if (this.data && this.dataFile === c.file) for (const s of this.data.suggestions) fresh.set(s.id, s);
    const cites = new Set(c.unit.cites);
    const effective = (s: Suggestion, st0: string | undefined, known: boolean) => {
      if (cites.has(s.key) || pending.has(s.key)) return "cited";
      const st = known ? s.status : st0 || s.status;
      return st === "cited" ? "open" : st;
    };
    // the server's map.sp counts code points in unit.plain; the panel (and the webview's plain.slice) uses UTF-16
    const po = new OffsetMap(c.plain);
    const out: MS[] = c.suggestions.map((m) => {
      const s = fresh.get(m.s.id) ?? m.s;
      const sp = m.map.sp && !po.identity ? [po.toUtf16(m.map.sp[0]), po.toUtf16(m.map.sp[1])] as [number, number] : m.map.sp;
      return { s, map: { ...m.map, ...(sp ? { sp } : {}), st: effective(s, m.map.st, fresh.has(m.s.id)) } };
    });
    // suggestions attached to this sentence after A's last segmentation (Add as span suggestion, orphan attach);
    // indexOf gives UTF-16 indices already
    const have = new Set(out.map((m) => m.s.id));
    const a = this.deps.state.getAnalysis(c.uri);
    for (const s of fresh.values()) {
      if (have.has(s.id) || s.anchor !== c.anchor) continue;
      const mapped = a?.segment.suggestions[String(s.id)];
      if (mapped && typeof mapped.u === "number" && mapped.u !== c.unitIndex) continue;
      const at = s.span ? c.plain.indexOf(s.span) : -1;
      out.push({ s, map: { u: c.unitIndex, st: effective(s, undefined, true), so: at >= 0,
        ...(at >= 0 ? { sp: [at, at + s.span!.length] as [number, number] } : {}) } });
    }
    return out;
  }

  private ui() {
    return { showSkipped: this.showSkipped, openEngine: this.openEngine };
  }

  /** Card ids in panel order (what Alt+Down/Up walk). */
  order(): number[] {
    const c = this.current;
    if (!c) return [];
    return visibleCards(groupsFor(c.unitIndex, this.suggestions()), this.ui()).map((m) => m.s.id);
  }

  render(opts: { keepScroll?: boolean; reveal?: number | null } = {}): void {
    const c = this.current;
    const st = this.deps.state.serverStatus;
    if (st !== "ready" || !c) {
      const empty = st === "starting" ? "citeditor server is starting…" : st !== "ready"
        ? `citeditor server is ${st === "error" ? "not running (error) — see the citeditor output" : "not running"}.`
        : "Place the cursor in a sentence of a chapter file.";
      this.post({ type: "render", view: null, empty, keepScroll: false, reveal: null });
      this.updateSpanMark();
      return;
    }
    const a = this.deps.state.getAnalysis(c.uri);
    const data = this.data && this.dataFile === c.file ? this.data : a?.file === c.file ? a.data : undefined;
    const view = buildView({
      file: c.file, unitIndex: c.unitIndex, unit: { ...c.unit, cites: [...new Set([...c.unit.cites, ...this.pendingCites()])] },
      anchor: c.anchor, suggestions: this.suggestions(), data, anchors: a?.file === c.file ? a.segment.anchors : undefined,
      total: a?.file === c.file ? a.segment.units.length : null, ticked: this.ticked, ui: this.ui(), focused: this.focused,
      selection: this.sel && this.sel.uri === c.uri.toString() ? this.sel : undefined,
      liveStatus: a?.segment.live.status,
    });
    this.post({ type: "render", view, empty: "", keepScroll: !!opts.keepScroll, reveal: opts.reveal ?? null });
    this.updateSpanMark();
  }

  setCurrent(c: CurrentSentence | undefined): void {
    const prev = this.current;
    const changed = !c || !prev || c.uri.toString() !== prev.uri.toString() || c.anchor !== prev.anchor;
    this.current = c;
    if (changed) {
      this.focused = null;
      this.localCited.clear();
    }
    if (c && this.dataFile !== c.file) {
      const a = this.deps.state.getAnalysis(c.uri);
      if (a && a.file === c.file) {
        this.data = a.data;
        this.dataFile = a.file;
      } else void this.refreshData();
    }
    if (this.focused !== null && !this.order().includes(this.focused)) this.focused = null;
    this.render({ keepScroll: !changed });
  }

  /** Refetch /api/data for the current file (statuses, notes, comments, bib keys) and re-render. */
  async refreshData(): Promise<void> {
    const c = this.current;
    if (!c || !this.deps.api.ready) return;
    const seq = ++this.dataSeq;
    try {
      const d = await this.deps.api.data(c.file);
      if (seq !== this.dataSeq || this.current?.file !== c.file) return;
      this.data = d;
      this.dataFile = c.file;
    } catch (e) {
      this.deps.output.appendLine(`[sidebar] data refresh failed: ${(e as Error).message}`);
    }
    this.render({ keepScroll: true });
  }

  // ------------------------------------------------------------------------------------------ messages

  async handle(raw: unknown): Promise<void> {
    if (!isFromWebview(raw)) return;
    const m = raw;
    this.received.push(m);
    if (this.received.length > 200) this.received.splice(0, this.received.length - 200);
    try {
      switch (m.type) {
        case "ready": this.lastMsg ? this.repost() : this.render(); break;
        case "rendered": this.rendered = m; break;
        case "cite": await this.citeCard(m.id, m.where); break;
        case "status": await this.setStatus(m.id, m.status); break;
        case "tick": await this.toggleTickCard(m.id); break;
        case "focus": this.focus(m.id, false); break;
        case "move": this.move(m.delta); break;
        case "focusSpan": {
          const first = this.suggestions().find((x) => x.map.so && x.map.sp && x.map.sp[0] === m.spanAt);
          if (first) this.focus(first.s.id, true);
          break;
        }
        case "citeGroup": await this.citeGroup(m.group); break;
        case "citeTicked": await this.citeTicked(m.where); break;
        case "clearTicks": await this.setTicked([]); this.render({ keepScroll: true }); break;
        case "toggleSkipped": this.showSkipped = !this.showSkipped; this.render({ keepScroll: true }); break;
        case "toggleEngine":
          if (this.openEngine.has(m.group)) this.openEngine.delete(m.group);
          else this.openEngine.add(m.group);
          this.render({ keepScroll: true });
          break;
        case "openPdf": await this.openPdf(m.key, m.page); break;
        case "openLink": if (DOI_RE.test(m.url)) await this.openExternal(vscode.Uri.parse(m.url)); break;
        case "selTick":
          if (this.sel) {
            this.sel.ticked = toggleTick(this.sel.ticked, m.key);
            this.render({ keepScroll: true });
          }
          break;
        case "selCite": await this.selCite([m.key]); break;
        case "selCiteTicked": if (this.sel) await this.selCite(this.sel.ticked.slice()); break;
        case "selAdd": await this.selAdd(m.k); break;
        case "selClose": this.sel = undefined; this.render({ keepScroll: true }); break;
      }
    } catch (e) {
      void vscode.window.showErrorMessage(`citeditor: ${(e as Error).message}`);
    } finally {
      this._onDidReceive.fire(m);
    }
  }

  // ------------------------------------------------------------------------------------------ actions

  focus(id: number | null, reveal: boolean): void {
    this.focused = id;
    this.render({ keepScroll: true, reveal: reveal ? id : null });
  }

  move(delta: number): void {
    this.focus(moveFocus(this.order(), this.focused, delta), true);
  }

  private focusNextOpen(afterId: number): void {
    const c = this.current;
    if (!c) return;
    const cards = visibleCards(groupsFor(c.unitIndex, this.suggestions()), this.ui());
    this.focus(nextOpen(cards, afterId), true);
  }

  private find(id: number): MS | undefined {
    return this.suggestions().find((m) => m.s.id === id);
  }

  private editorFor(uri: vscode.Uri): vscode.TextEditor | undefined {
    const a = vscode.window.activeTextEditor;
    if (a && a.document.uri.toString() === uri.toString()) return a;
    return vscode.window.visibleTextEditors.find((e) => e.document.uri.toString() === uri.toString());
  }

  private cursorFor(uri: vscode.Uri, fallback: vscode.Position): vscode.Position {
    return this.editorFor(uri)?.selection.active ?? this.lastCursor.get(uri.toString()) ?? fallback;
  }

  /**
   * POST /api/cite for the current sentence and apply the returned edit to the document.
   * `cursorAt` (mode cursor): a remembered position, moved through the edits since it was taken; default: the cursor.
   * Returns where the inserted text ends (as a DocMark of the new version), or undefined (nothing inserted / failed).
   */
  async citeKeys(keys: string[], where: CiteWhere, span?: string, cursorAt?: DocMark): Promise<DocMark | undefined> {
    const c = this.current;
    if (!c || !keys.length) return undefined;
    const doc = await vscode.workspace.openTextDocument(c.uri);
    const version = doc.version;
    const text = doc.getText();
    const off = new OffsetMap(text);
    const start = off.toCodePoint(doc.offsetAt(c.range.start));
    let cursor: number | undefined;
    if (where === "cursor") {
      const u16 = cursorAt ? currentOffset(doc, cursorAt) : doc.offsetAt(this.cursorFor(c.uri, c.range.end));
      if (u16 === undefined) {
        void vscode.window.showWarningMessage("citeditor: the selected text was edited meanwhile; select it again.");
        return undefined;
      }
      cursor = off.toCodePoint(u16);
    }
    let res;
    try {
      res = await this.deps.api.cite({ name: c.file, text, keys, anchor: c.anchor, start, mode: where, span, cursor });
    } catch (e) {
      void vscode.window.showErrorMessage(`citeditor: cite failed: ${(e as Error).message}`);
      return undefined;
    }
    if (!res.edit) {
      vscode.window.setStatusBarMessage("citeditor: already cited there", 3000);
      return undefined;
    }
    if (doc.version !== version) {
      void vscode.window.showWarningMessage("citeditor: the document changed while citing; try again.");
      return undefined;
    }
    const e = res.edit;
    const range = rangeOf(doc, off, e.from, e.to);
    // earlier panel cites still waiting for the re-segmentation stay (only this edit comes between)
    const stillPending = this.pendingCites();
    this.localCited.clear();
    for (const k of stillPending) this.localCited.add(k);
    const we = new vscode.WorkspaceEdit();
    we.replace(c.uri, range, e.text);
    if (!(await vscode.workspace.applyEdit(we))) {
      void vscode.window.showErrorMessage("citeditor: could not apply the cite edit.");
      return undefined;
    }
    for (const k of keys) this.localCited.add(k);
    this.localCitedVersion = doc.version;
    const endPos = doc.positionAt(off.toUtf16(e.from) + e.text.length);
    const ed = this.editorFor(c.uri);
    if (ed) ed.revealRange(new vscode.Range(range.start, endPos), vscode.TextEditorRevealType.InCenterIfOutsideViewport);
    vscode.window.setStatusBarMessage(`citeditor: inserted ${keys.join(", ")}`, 4000);
    return markAt(doc, endPos);
  }

  async citeCard(id: number, where: CiteWhere): Promise<boolean> {
    const m = this.find(id);
    if (!m) return false;
    if (where === "span" && !(m.s.span && m.map.so)) return false;
    const end = await this.citeKeys([m.s.key], where, where === "span" ? m.s.span! : undefined);
    if (end === undefined) return false;
    this.focusNextOpen(id);
    return true;
  }

  async citeFocused(where: CiteWhere): Promise<boolean> {
    if (this.focused === null) {
      vscode.window.setStatusBarMessage("citeditor: no card focused (Alt+Down)", 3000);
      return false;
    }
    return this.citeCard(this.focused, where);
  }

  /** Shift+Alt+Enter: the ticked cards at the cursor, else the focused card at the cursor. */
  async citeSelectedAtCursor(): Promise<boolean> {
    if (this.ticked.length) return this.citeTicked("cursor");
    return this.citeFocused("cursor");
  }

  /** Cite all ticked cards of the sentence (tick order) at the end / after the first ticked card's span / at the cursor. */
  async citeTicked(where: CiteWhere): Promise<boolean> {
    const keys = this.ticked.slice();
    if (!keys.length) return false;
    let span: string | undefined;
    if (where === "span") {
      const first = this.suggestions().find((m) => m.s.key === keys[0] && m.s.span && m.map.so);
      if (!first) {
        void vscode.window.showWarningMessage("citeditor: no span on the first ticked card.");
        return false;
      }
      span = first.s.span!;
    }
    if ((await this.citeKeys(keys, where, span)) === undefined) return false;
    await this.setTicked([]);
    this.render({ keepScroll: true });
    return true;
  }

  /** Block header button: the cards ticked in this block, after its span (or at the end for the whole-sentence block). */
  async citeGroup(groupId: string): Promise<boolean> {
    const c = this.current;
    if (!c) return false;
    const g = groupsFor(c.unitIndex, this.suggestions()).find((x) => x.id === groupId);
    if (!g) return false;
    const keys = groupTicked(g, this.ticked);
    if (!keys.length) return false;
    if ((await this.citeKeys(keys, g.span ? "span" : "end", g.span || undefined)) === undefined) return false;
    await this.setTicked(this.ticked.filter((k) => !keys.includes(k)));
    this.render({ keepScroll: true });
    return true;
  }

  async setStatus(id: number, status: "open" | "skipped" | "rejected"): Promise<boolean> {
    const m = this.find(id);
    if (!m) return false;
    try {
      await this.deps.api.setStatus(id, status);
    } catch (e) {
      void vscode.window.showErrorMessage(`citeditor: ${(e as Error).message}`);
      return false;
    }
    const s = this.data?.suggestions.find((x) => x.id === id);
    if (s) s.status = status;
    else m.s.status = status;
    if (status === "skipped" || status === "rejected") this.focusNextOpen(id);
    else this.render({ keepScroll: true });
    return true;
  }

  async toggleTickCard(id: number): Promise<void> {
    const m = this.find(id);
    if (!m) return;
    await this.setTicked(toggleTick(this.ticked, m.s.key));
    this.focused = id;
    this.render({ keepScroll: true });
  }

  /** PDF link of a card: the configured viewer (built-in tab at the page with the quote highlighted, see pdfViewer.ts). */
  async openPdf(key: string, page: number | null): Promise<boolean> {
    if (!/^[A-Za-z0-9_:+.\-]+$/.test(key)) return false;
    const quote = this.data?.suggestions.find((x) => x.key === key && (!page || x.page === page) && x.quote)?.quote
      ?? selQuote(this.sel, key);
    return (await vscode.commands.executeCommand<boolean>("citeditor.openPdf", key, page, quote)) ?? false;
  }

  /** Span of the focused card highlighted in the editor (like the web UI's s-span mark). */
  private updateSpanMark(): void {
    const c = this.current;
    for (const ed of vscode.window.visibleTextEditors) ed.setDecorations(this.spanDeco, []);
    if (!c || this.focused === null) return;
    const ed = this.editorFor(c.uri);
    const m = c.suggestions.find((x) => x.s.id === this.focused);
    if (!ed || !m || !m.map.so) return;
    let r = m.spanRange;
    const a = this.deps.state.getAnalysis(c.uri);
    if (!r && m.map.sr && a && a.docVersion === ed.document.version) r = rangeOf(ed.document, a.offsets, m.map.sr[0], m.map.sr[1]);
    if (r) ed.setDecorations(this.spanDeco, [r]);
  }

  // ------------------------------------------------------------------------------------------ live selection

  private onSelection(e: vscode.TextEditorSelectionChangeEvent): void {
    this.lastCursor.set(e.textEditor.document.uri.toString(), e.selections[0].active);
    if (this.selTimer) clearTimeout(this.selTimer);
    this.selTimer = setTimeout(() => void this.selCheck(e.textEditor), SEL_DELAY);
  }

  /** Start the live analysis when >= 2 words inside the current sentence are selected. Returns true if started. */
  async selCheck(ed: vscode.TextEditor): Promise<boolean> {
    const c = this.current;
    if (!c || ed.document.uri.toString() !== c.uri.toString() || !this.deps.api.ready) return false;
    const doc = ed.document, sel = ed.selection;
    if (sel.isEmpty) return false;
    const r = c.range;
    if (sel.start.isBefore(r.start) || doc.offsetAt(sel.end) > doc.offsetAt(r.end) + 1) return false;
    const q = selectionQuery(doc.getText(sel));
    if (!q) return false;
    if (this.sel && this.sel.text === q && this.sel.anchor === c.anchor && this.sel.status !== "error") return false;
    const seq = ++this.selSeq;
    const end = markAt(doc, sel.end);
    this.sel = { seq, uri: c.uri.toString(), anchor: c.anchor, text: q, end, status: "loading", results: [], ticked: [] };
    this.render({ keepScroll: true });
    try {
      const res = await this.deps.api.liveSelection(q, c.plain);
      if (!this.sel || this.sel.seq !== seq) return true;
      Object.assign(this.sel, { status: "done", results: res.results as SelResult[], mode: res.mode as string,
        judged: !!res.judged, ms: res.ms as number });
    } catch (e) {
      if (!this.sel || this.sel.seq !== seq) return true;
      Object.assign(this.sel, { status: "error", error: (e as Error).message });
    }
    this.render({ keepScroll: true });
    return true;
  }

  async selCite(keys: string[]): Promise<boolean> {
    const L = this.sel;
    if (!L || !keys.length) return false;
    const end = await this.citeKeys(keys, "cursor", undefined, L.end);
    if (end === undefined) return false;
    L.end = end;
    L.ticked = L.ticked.filter((k) => !keys.includes(k));
    this.render({ keepScroll: true });
    return true;
  }

  /** "Add as span suggestion": store the selection result as a manual suggestion for the selected span. */
  async selAdd(k: number): Promise<number | undefined> {
    const L = this.sel, c = this.current;
    if (!L || !c) return undefined;
    const r = L.results[k];
    if (!r) return undefined;
    const p = (r.passages || [])[0];
    const { passages: _p, ...rest } = r;
    void _p;
    let authors = r.authors;
    try {
      const a = JSON.parse(r.authors || "[]");
      if (Array.isArray(a)) authors = a.length > 3 ? `${a[0]} et al.` : a.join(", ");
    } catch {
      /* plain */
    }
    const span = selPlain(L.text);
    const x = await this.deps.api.addSuggestion({ name: c.file, anchor: c.anchor, line: c.unit.line, span,
      query: "selection: " + L.text, result: { ...rest, authors, quote: p?.text, page: p?.page ?? undefined } as never });
    await this.refreshData();
    vscode.window.setStatusBarMessage(x.duplicate ? `citeditor: ${r.key} is already a suggestion for this span`
      : `citeditor: added ${r.key} as a suggestion for “${span}”`, 4000);
    return x.id;
  }

  // ------------------------------------------------------------------------------------------ orphans

  /** Orphaned suggestions of the current file (sentence gone); pick one to attach it to the current sentence. */
  async showOrphaned(arg?: { id?: number }): Promise<number | undefined> {
    const c = this.current;
    if (!c) {
      void vscode.window.showInformationMessage("citeditor: place the cursor in a sentence first.");
      return undefined;
    }
    const doc = await vscode.workspace.openTextDocument(c.uri);
    const a = this.deps.state.getAnalysis(c.uri);
    const seg = a && a.docVersion === doc.version ? a.segment : await this.deps.api.segment(c.file, doc.getText());
    const data = await this.deps.api.data(c.file);
    const orphans = data.suggestions.filter((s) => seg.suggestions[String(s.id)] && seg.suggestions[String(s.id)].u === null);
    let id = arg?.id;
    if (id === undefined) {
      if (!orphans.length) {
        void vscode.window.showInformationMessage("citeditor: no orphaned suggestions in this file.");
        return undefined;
      }
      const pick = await vscode.window.showQuickPick(orphans.map((s) => ({
        label: s.key, description: [s.status, s.source, s.span ? `span “${s.span}”` : ""].filter(Boolean).join(" · "),
        detail: `${s.title ?? ""} — was: ${s.anchor.slice(0, 140)}`, id: s.id,
      })), { title: "Orphaned suggestions: attach to the current sentence", matchOnDescription: true, matchOnDetail: true });
      if (!pick) return undefined;
      id = pick.id;
    } else if (!orphans.some((s) => s.id === id)) {
      throw new Error(`suggestion ${id} is not orphaned`);
    }
    await this.deps.api.reanchor(id, c.anchor, c.unit.line);
    await this.refreshData();
    return id;
  }
}

// ------------------------------------------------------------------------------------------------ register

export function register(ctx: vscode.ExtensionContext, deps: Deps): void {
  const ctl = new SidebarController(ctx, deps);
  ctx.subscriptions.push(ctl, vscode.window.registerWebviewViewProvider(VIEW_ID, ctl,
    { webviewOptions: { retainContextWhenHidden: true } }));
  const cmd = (id: string, fn: (...a: never[]) => unknown) => ctx.subscriptions.push(vscode.commands.registerCommand(id, fn));
  cmd("citeditor.focusSuggestions", () => vscode.commands.executeCommand(`${VIEW_ID}.focus`));
  // The view lives in the secondary (right) side bar, which VS Code keeps closed by default: open it once per workspace
  // when the first thesis sentence is published, then give the focus back to the editor. Closing it later is respected.
  const SHOWN = "citeditor.suggestionsShownOnce";
  if (!ctx.workspaceState.get<boolean>(SHOWN)) {
    const once = deps.state.onDidChangeCurrent((c) => {
      if (!c) return;
      once.dispose();
      void ctx.workspaceState.update(SHOWN, true);
      void Promise.resolve(vscode.commands.executeCommand(`${VIEW_ID}.focus`))
        .then(() => vscode.commands.executeCommand("workbench.action.focusActiveEditorGroup"), () => undefined);
    });
    ctx.subscriptions.push(once);
  }
  cmd("citeditor.nextCard", () => ctl.move(1));
  cmd("citeditor.prevCard", () => ctl.move(-1));
  cmd("citeditor.citeFocusedAtEnd", () => ctl.citeFocused("end"));
  cmd("citeditor.citeSelectedAtCursor", () => ctl.citeSelectedAtCursor());
  cmd("citeditor.skipCard", () => (ctl.focused === null ? false : ctl.setStatus(ctl.focused, "skipped")));
  cmd("citeditor.rejectCard", () => (ctl.focused === null ? false : ctl.setStatus(ctl.focused, "rejected")));
  cmd("citeditor.toggleSelectCard", () => (ctl.focused === null ? undefined : ctl.toggleTickCard(ctl.focused)));
  cmd("citeditor.showOrphaned", (arg?: { id?: number }) => ctl.showOrphaned(arg));
  cmd(TEST_COMMAND, () => ctl);
}

/** passage text of a key in the Selection box results (for highlighting it in the PDF) */
function selQuote(sel: SelLive | undefined, key: string): string {
  const r = sel?.results?.find((x) => x.key === key) as { passages?: { text?: string }[] } | undefined;
  return r?.passages?.[0]?.text ?? "";
}
