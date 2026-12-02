/**
 * Feature A — sentence tracking, gutter marks, cite code actions.
 *
 *  - Segmentation: every open chapter document (server.fileFor(doc)) is sent to POST /api/segment (debounced on
 *    edits, at once on open / server start / data-version change); /api/data is fetched when the server's data
 *    version moved. The result is published as a DocAnalysis (state.setAnalysis) for B and C.
 *  - Current sentence: the unit at the cursor of the active editor is published with state.setCurrent (again
 *    after every re-analysis, so B sees status changes).
 *  - Decorations like the web UI: gutter icon per line (blue dot = open suggestions, blue ring = engine
 *    candidates only, green = all handled, orange diamond = review says a citation is needed), a background on
 *    the current sentence and on the spans of its open suggestions.
 *  - Code actions (QuickFix) on a sentence with open suggestions: "Cite <key> at end of sentence",
 *    "Cite <key> after “span”", "Cite <key> at cursor" for the top TOP_N, then "More citation suggestions…".
 *    Citing goes through POST /api/cite (server computes the edit, merging into an existing \cite) and is
 *    applied with a WorkspaceEdit; the server never writes the .tex.
 *  - Commands: refreshDocument, nextSentence, prevSentence, nextOpenSentence (declared in package.json) and the
 *    internal citeAtEnd, citeAtCursor, citeAfterSpan, citeMore, nextOpen (alias), _marksDebug (test hook).
 */
import * as vscode from "vscode";
import type { CiteMode, DataResponse, Edit, Suggestion } from "../api";
import { Deps } from "../deps";
import { currentOffset, DocMark, markAt } from "../docChanges";
import { OffsetMap } from "../offsets";
import { CurrentSentence, DocAnalysis, MappedSuggestion, rangeOf, suggestionsByUnit } from "../state";
import { LineMark, lineMarks, nextOpenUnit, openSuggestions, shortSpan, unitAt, UnitState, unitStates } from "./marks/model";

export const COMMANDS = ["citeditor.refreshDocument", "citeditor.nextSentence", "citeditor.prevSentence",
  "citeditor.nextOpenSentence"];

/** Registered without a package.json contribution (code actions, keybinding-free helpers, tests). */
export const INTERNAL_COMMANDS = {
  citeAtEnd: "citeditor.citeAtEnd",
  citeAtCursor: "citeditor.citeAtCursor",
  citeAfterSpan: "citeditor.citeAfterSpan",
  citeMore: "citeditor.citeMore",
  nextOpen: "citeditor.nextOpen",
  debug: "citeditor._marksDebug",
};

/** suggestions offered directly as code actions; the rest via "More…" */
export const TOP_N = 3;
const DEBOUNCE_MS = 350;
export const CODE_ACTION_KIND = vscode.CodeActionKind.QuickFix.append("citeditor");

type MarkName = LineMark["mark"];
const MARKS: MarkName[] = ["open", "needs", "engine", "done"];
const MARK_TITLE: Record<MarkName, (m: LineMark) => string> = {
  open: (m) => `citeditor: ${m.open} open suggestion(s)`,
  needs: () => "citeditor: needs a citation (review)",
  engine: () => "citeditor: engine candidates only",
  done: () => "citeditor: all suggestions handled",
};
const RULER: Partial<Record<MarkName, string>> = { open: "#3b82f6aa", needs: "#f59e0baa" };

/** Arguments of the cite commands (all optional: default = active editor, current sentence, cursor). */
export interface CiteArgs {
  uri?: string;
  keys?: string[];
  /** unit index in the analysis the action was computed for (checked against anchor) */
  unitIndex?: number;
  anchor?: string;
  span?: string;
  /** code-point offset in the document text (mode cursor); only valid for the version it was taken at */
  cursor?: number;
  /**
   * the cursor as (UTF-16 offset, document version), set by the code actions: when the document changed between
   * computing the actions and running one, the cursor is moved through those edits (refused if its text was replaced)
   */
  cursorMark?: DocMark;
}

export interface CiteResult {
  applied: boolean;
  edit: Edit | null;
  keys: string[];
  message?: string;
}

/** Plain-JSON view of what is drawn (returned by the citeditor._marksDebug test hook). */
export interface MarksDebug {
  file?: string;
  docVersion: number;
  analysedVersion?: number;
  units: number;
  lines: Record<MarkName, number[]>;
  current?: { unitIndex: number; start: [number, number]; end: [number, number] };
  spans: { start: [number, number]; end: [number, number]; text: string }[];
  states?: UnitState[];
}

const pos2 = (p: vscode.Position): [number, number] => [p.line, p.character];

class EditorMarks implements vscode.Disposable {
  private readonly gutter: Record<MarkName, vscode.TextEditorDecorationType>;
  private readonly curDeco: vscode.TextEditorDecorationType;
  private readonly spanDeco: vscode.TextEditorDecorationType;
  private readonly timers = new Map<string, NodeJS.Timeout>();
  private readonly running = new Map<string, Promise<DocAnalysis | undefined>>();
  private readonly queued = new Map<string, Promise<DocAnalysis | undefined>>();
  private readonly dataCache = new Map<string, DataResponse>();
  private readonly forceData = new Set<string>();
  private readonly drawn = new Map<string, MarksDebug>();
  private lastError = "";

  constructor(private readonly ctx: vscode.ExtensionContext, private readonly deps: Deps) {
    const icon = (n: string) => vscode.Uri.joinPath(ctx.extensionUri, "media", "marks", `${n}.svg`);
    this.gutter = Object.fromEntries(MARKS.map((m) => [m, vscode.window.createTextEditorDecorationType({
      gutterIconPath: icon(m),
      gutterIconSize: "contain",
      overviewRulerColor: RULER[m],
      overviewRulerLane: vscode.OverviewRulerLane.Left,
    })])) as Record<MarkName, vscode.TextEditorDecorationType>;
    this.curDeco = vscode.window.createTextEditorDecorationType({
      backgroundColor: new vscode.ThemeColor("editor.rangeHighlightBackground"),
      rangeBehavior: vscode.DecorationRangeBehavior.ClosedClosed,
    });
    this.spanDeco = vscode.window.createTextEditorDecorationType({
      backgroundColor: "rgba(250, 204, 21, 0.22)",
      borderColor: "rgba(234, 179, 8, 0.7)",
      borderStyle: "none none solid none",
      borderWidth: "1px",
      rangeBehavior: vscode.DecorationRangeBehavior.ClosedClosed,
    });
  }

  dispose(): void {
    for (const t of this.timers.values()) clearTimeout(t);
    for (const d of [...Object.values(this.gutter), this.curDeco, this.spanDeco]) d.dispose();
  }

  // ------------------------------------------------------------------------------------------ analysis

  private file(doc: vscode.TextDocument): string | undefined {
    if (doc.isClosed || doc.uri.scheme !== "file") return undefined;
    return this.deps.server.fileFor(doc);
  }

  schedule(doc: vscode.TextDocument, ms = DEBOUNCE_MS): void {
    if (!this.file(doc)) return;
    const key = doc.uri.toString();
    clearTimeout(this.timers.get(key));
    this.timers.set(key, setTimeout(() => {
      this.timers.delete(key);
      void this.analyse(doc);
    }, ms));
  }

  /** Segment `doc` now (after a run already in flight). Resolves with the published analysis, if any. */
  analyse(doc: vscode.TextDocument, forceData = false): Promise<DocAnalysis | undefined> {
    const file = this.file(doc);
    if (!file || !this.deps.api.ready) return Promise.resolve(undefined);
    if (forceData) this.forceData.add(file);
    const key = doc.uri.toString();
    clearTimeout(this.timers.get(key));
    this.timers.delete(key);
    const q = this.queued.get(key);
    if (q) return q; // a run that has not started yet reads the newest text anyway
    const prev = this.running.get(key) ?? Promise.resolve(undefined);
    const p = prev.catch(() => undefined).then(() => {
      this.queued.delete(key);
      return this.run(doc, file);
    });
    this.queued.set(key, p);
    this.running.set(key, p);
    void p.finally(() => {
      if (this.running.get(key) === p) this.running.delete(key);
    });
    return p;
  }

  /** Analysis matching the document's current version (re-segments when stale). */
  async fresh(doc: vscode.TextDocument): Promise<DocAnalysis | undefined> {
    const a = this.deps.state.getAnalysis(doc.uri);
    if (a && a.docVersion === doc.version) return a;
    return this.analyse(doc);
  }

  private async run(doc: vscode.TextDocument, file: string): Promise<DocAnalysis | undefined> {
    const { api, state } = this.deps;
    try {
      for (let attempt = 0; attempt < 5; attempt++) {
        if (doc.isClosed) return undefined;
        const text = doc.getText();
        const version = doc.version;
        const segment = await api.segment(file, text);
        let data = this.dataCache.get(file);
        if (!data || data.version !== segment.version || this.forceData.has(file)) {
          this.forceData.delete(file);
          data = await api.data(file);
          this.dataCache.set(file, data);
        }
        if (doc.version !== version) continue; // edited meanwhile: the offsets would be off
        const a: DocAnalysis = { uri: doc.uri, file, docVersion: version, text, offsets: new OffsetMap(text),
          segment, data };
        state.setAnalysis(a);
        this.lastError = "";
        this.render(doc);
        const ed = vscode.window.activeTextEditor;
        if (ed && ed.document === doc) this.updateCurrent(ed, true);
        return a;
      }
      this.schedule(doc);
      return undefined;
    } catch (e) {
      const msg = (e as Error).message;
      if (msg !== this.lastError) this.deps.output.appendLine(`[marks] analysis of ${file} failed: ${msg}`);
      this.lastError = msg;
      return undefined;
    }
  }

  // ------------------------------------------------------------------------------------------ drawing

  render(doc: vscode.TextDocument): void {
    const a = this.deps.state.getAnalysis(doc.uri);
    const eds = vscode.window.visibleTextEditors.filter((e) => e.document === doc);
    if (!a) {
      for (const ed of eds) for (const d of [...Object.values(this.gutter), this.curDeco, this.spanDeco]) ed.setDecorations(d, []);
      this.drawn.delete(doc.uri.toString());
      return;
    }
    const states = unitStates(a.segment, a.data);
    const lines = lineMarks(a.segment.units, states);
    const byMark: Record<MarkName, vscode.DecorationOptions[]> = { open: [], needs: [], engine: [], done: [] };
    for (const m of lines) {
      const line = doc.positionAt(a.offsets.toUtf16(a.segment.units[m.units[0]].start)).line;
      byMark[m.mark].push({ range: new vscode.Range(line, 0, line, 0),
        hoverMessage: MARK_TITLE[m.mark](m) });
    }
    const cur = this.deps.state.current;
    const curOk = cur && cur.uri.toString() === doc.uri.toString() && cur.unitIndex < a.segment.units.length
      && a.segment.units[cur.unitIndex].norm === cur.anchor;
    const curRanges = curOk ? [cur.range] : [];
    const spans: vscode.Range[] = [];
    if (curOk) {
      const seen = new Set<string>();
      for (const ms of cur.suggestions) {
        if (ms.map.st !== "open" || !ms.spanRange) continue;
        const k = `${ms.spanRange.start.line}:${ms.spanRange.start.character}-${ms.spanRange.end.line}:${ms.spanRange.end.character}`;
        if (seen.has(k)) continue;
        seen.add(k);
        spans.push(ms.spanRange);
      }
    }
    for (const ed of eds) {
      for (const m of MARKS) ed.setDecorations(this.gutter[m], byMark[m]);
      ed.setDecorations(this.curDeco, curRanges);
      ed.setDecorations(this.spanDeco, spans);
    }
    const lineNos = (m: MarkName) => byMark[m].map((d) => d.range.start.line);
    this.drawn.set(doc.uri.toString(), {
      file: a.file, docVersion: doc.version, analysedVersion: a.docVersion, units: a.segment.units.length,
      lines: { open: lineNos("open"), needs: lineNos("needs"), engine: lineNos("engine"), done: lineNos("done") },
      current: curOk ? { unitIndex: cur.unitIndex, start: pos2(cur.range.start), end: pos2(cur.range.end) } : undefined,
      spans: spans.map((r) => ({ start: pos2(r.start), end: pos2(r.end), text: doc.getText(r) })),
    });
  }

  // ------------------------------------------------------------------------------------------ current sentence

  /** Unit index at a document position in analysis `a` (-1 = none). */
  unitAtPos(doc: vscode.TextDocument, a: DocAnalysis, pos: vscode.Position): number {
    const cp = a.offsets.toCodePoint(doc.offsetAt(pos));
    return unitAt(a.segment.units, cp, (p) => doc.positionAt(a.offsets.toUtf16(p)).line);
  }

  buildCurrent(doc: vscode.TextDocument, a: DocAnalysis, i: number): CurrentSentence {
    const unit = a.segment.units[i];
    const suggestions: MappedSuggestion[] = (suggestionsByUnit(a).get(i) ?? []).map((ms) => ({
      ...ms,
      spanRange: ms.map.so && ms.map.sr ? rangeOf(doc, a.offsets, ms.map.sr[0], ms.map.sr[1]) : undefined,
    }));
    return { uri: doc.uri, file: a.file, unitIndex: i, anchor: unit.norm, range: rangeOf(doc, a.offsets, unit.start, unit.end),
      plain: unit.plain, unit, suggestions };
  }

  /** Publish the unit at the cursor of `ed` (force: also when it is the same unit, e.g. after re-analysis). */
  updateCurrent(ed: vscode.TextEditor, force = false): void {
    const doc = ed.document;
    const a = this.deps.state.getAnalysis(doc.uri);
    if (!a) return;
    let i = this.unitAtPos(doc, a, ed.selection.active);
    const cur = this.deps.state.current;
    const same = cur && cur.uri.toString() === doc.uri.toString();
    if (i < 0) {
      // between sentences: keep the previous one of this document if it still exists (like the web UI)
      if (!same || !force) return;
      i = a.segment.units.findIndex((u) => u.norm === cur.anchor);
      if (i < 0) return;
    }
    if (!force && same && cur.unitIndex === i && cur.anchor === a.segment.units[i].norm) return;
    this.deps.state.setCurrent(this.buildCurrent(doc, a, i));
    this.render(doc);
  }

  // ------------------------------------------------------------------------------------------ navigation

  async move(d: number, onlyOpen = false): Promise<number> {
    const ed = vscode.window.activeTextEditor;
    if (!ed || !this.file(ed.document)) return -1;
    const doc = ed.document;
    const a = await this.fresh(doc);
    if (!a || !a.segment.units.length) return -1;
    const cur = this.deps.state.current;
    let from = cur && cur.uri.toString() === doc.uri.toString() && a.segment.units[cur.unitIndex]?.norm === cur.anchor
      ? cur.unitIndex : this.unitAtPos(doc, a, ed.selection.active);
    let to: number;
    if (onlyOpen) {
      to = nextOpenUnit(unitStates(a.segment, a.data), from, d);
      if (to < 0) {
        void vscode.window.showInformationMessage("citeditor: no sentence with open suggestions");
        return -1;
      }
    } else {
      if (from < 0) from = d > 0 ? -1 : a.segment.units.length;
      to = Math.max(0, Math.min(a.segment.units.length - 1, from + d));
    }
    const u = a.segment.units[to];
    const p = doc.positionAt(a.offsets.toUtf16(u.start));
    ed.selection = new vscode.Selection(p, p);
    ed.revealRange(rangeOf(doc, a.offsets, u.start, u.end), vscode.TextEditorRevealType.InCenterIfOutsideViewport);
    this.deps.state.setCurrent(this.buildCurrent(doc, a, to));
    this.render(doc);
    return to;
  }

  // ------------------------------------------------------------------------------------------ citing

  private async docFor(args: CiteArgs): Promise<vscode.TextDocument | undefined> {
    if (args.uri) {
      const uri = vscode.Uri.parse(args.uri);
      return vscode.workspace.textDocuments.find((d) => d.uri.toString() === uri.toString())
        ?? vscode.workspace.openTextDocument(uri);
    }
    return vscode.window.activeTextEditor?.document;
  }

  /** The unit the arguments point at (unitIndex + anchor, else the current sentence, else the cursor). */
  private unitFor(doc: vscode.TextDocument, a: DocAnalysis, args: CiteArgs): number {
    const units = a.segment.units;
    if (args.unitIndex !== undefined && units[args.unitIndex] && (!args.anchor || units[args.unitIndex].norm === args.anchor))
      return args.unitIndex;
    if (args.anchor) {
      const i = units.findIndex((u) => u.norm === args.anchor);
      if (i >= 0) return i;
    }
    const cur = this.deps.state.current;
    if (cur && cur.uri.toString() === doc.uri.toString() && units[cur.unitIndex]?.norm === cur.anchor) return cur.unitIndex;
    const ed = vscode.window.visibleTextEditors.find((e) => e.document === doc);
    return ed ? this.unitAtPos(doc, a, ed.selection.active) : -1;
  }

  async cite(mode: CiteMode, args: CiteArgs = {}): Promise<CiteResult | undefined> {
    const doc = await this.docFor(args);
    const file = doc && this.file(doc);
    if (!doc || !file) {
      void vscode.window.showWarningMessage("citeditor: open a thesis chapter first");
      return undefined;
    }
    try {
      for (let attempt = 0; attempt < 3; attempt++) {
        const a = await this.fresh(doc);
        if (!a) throw new Error("the document could not be segmented (server down?)");
        if (a.docVersion !== doc.version) continue; // edited while segmenting: offsets below must match the text
        const i = this.unitFor(doc, a, args);
        if (i < 0 && mode !== "cursor") throw new Error("no sentence at the cursor");
        const unit = i >= 0 ? a.segment.units[i] : undefined;
        let keys = (args.keys ?? []).filter(Boolean);
        if (!keys.length) {
          if (!unit) throw new Error("no sentence at the cursor");
          const picked = await this.pickSuggestions(a, i, true);
          if (!picked?.length) return undefined;
          keys = picked.map((s) => s.key);
        }
        let span = args.span;
        if (mode === "span" && !span) {
          const s = (suggestionsByUnit(a).get(i) ?? []).find((x) => keys.includes(x.s.key) && x.s.span && x.map.so);
          span = s?.s.span ?? undefined;
          if (!span) throw new Error("no span for these keys in this sentence");
        }
        let cursor = args.cursor;
        if (mode === "cursor" && args.cursorMark) {
          const o = currentOffset(doc, args.cursorMark);
          if (o === undefined) throw new Error("the text at the cursor was edited meanwhile; place the cursor again");
          cursor = a.offsets.toCodePoint(o);
        }
        if (mode === "cursor" && cursor === undefined) {
          const ed = vscode.window.visibleTextEditors.find((e) => e.document === doc);
          if (!ed) throw new Error("no cursor");
          cursor = a.offsets.toCodePoint(doc.offsetAt(ed.selection.active));
        }
        const version = doc.version;
        const res = await this.deps.api.cite({ name: file, text: a.text, keys, anchor: unit?.norm, start: unit?.start,
          mode, span, cursor });
        if (doc.version !== version) continue; // edited while the server computed the edit: redo
        if (!res.edit) {
          vscode.window.setStatusBarMessage(`citeditor: ${keys.join(", ")} already cited there`, 4000);
          return { applied: false, edit: null, keys, message: "already cited" };
        }
        const we = new vscode.WorkspaceEdit();
        we.replace(doc.uri, rangeOf(doc, a.offsets, res.edit.from, res.edit.to), res.edit.text);
        const ok = await vscode.workspace.applyEdit(we);
        if (!ok) throw new Error("VS Code rejected the edit");
        vscode.window.setStatusBarMessage(`citeditor: inserted ${keys.join(", ")}`, 4000);
        await this.analyse(doc); // cited status shows at once (the unit's \cite now has the key)
        return { applied: true, edit: res.edit, keys };
      }
      throw new Error("the document kept changing; try again");
    } catch (e) {
      void vscode.window.showErrorMessage(`citeditor: cite failed: ${(e as Error).message}`);
      return { applied: false, edit: null, keys: args.keys ?? [], message: (e as Error).message };
    }
  }

  private async pickSuggestions(a: DocAnalysis, i: number, many: boolean): Promise<Suggestion[] | undefined> {
    const open = openSuggestions(a.segment, a.data, i);
    if (!open.length) {
      void vscode.window.showInformationMessage("citeditor: no open suggestions for this sentence");
      return undefined;
    }
    const items = open.map((s) => ({
      label: s.key,
      description: [s.source, s.verdict, s.year].filter(Boolean).join(" · "),
      detail: [s.title, s.span ? `span: “${shortSpan(s.span, 60)}”` : ""].filter(Boolean).join("  —  "),
      s,
    }));
    if (many) {
      const r = await vscode.window.showQuickPick(items, { canPickMany: true, title: "Cite which suggestions?" });
      return r?.map((x) => x.s);
    }
    const r = await vscode.window.showQuickPick(items, { title: "Cite which suggestion?" });
    return r ? [r.s] : undefined;
  }

  /** "More…": quick pick over all open suggestions of the sentence, then where to cite. */
  async citeMore(args: CiteArgs & { mode?: CiteMode } = {}): Promise<CiteResult | undefined> {
    const doc = await this.docFor(args);
    if (!doc || !this.file(doc)) return undefined;
    const a = await this.fresh(doc);
    if (!a) return undefined;
    const i = this.unitFor(doc, a, args);
    if (i < 0) return undefined;
    let keys = args.keys;
    let picked: Suggestion | undefined;
    if (!keys?.length) {
      picked = (await this.pickSuggestions(a, i, false))?.[0];
      if (!picked) return undefined;
      keys = [picked.key];
    }
    let mode = args.mode;
    if (!mode) {
      const so = picked?.span && a.segment.suggestions[String(picked.id)]?.so;
      const where = await vscode.window.showQuickPick([
        { label: "At end of sentence", mode: "end" as CiteMode },
        ...(so ? [{ label: `After “${shortSpan(picked!.span!)}”`, mode: "span" as CiteMode }] : []),
        { label: "At cursor", mode: "cursor" as CiteMode },
      ], { title: `Cite ${keys.join(", ")}` });
      if (!where) return undefined;
      mode = where.mode;
    }
    return this.cite(mode, { ...args, keys, unitIndex: i, anchor: a.segment.units[i].norm,
      span: mode === "span" ? picked?.span ?? args.span : undefined });
  }

  // ------------------------------------------------------------------------------------------ code actions

  async codeActions(doc: vscode.TextDocument, range: vscode.Range | vscode.Selection): Promise<vscode.CodeAction[]> {
    if (!this.file(doc)) return [];
    const a = await this.fresh(doc);
    if (!a) return [];
    const i = this.unitAtPos(doc, a, range.start);
    if (i < 0) return [];
    const unit = a.segment.units[i];
    const open = openSuggestions(a.segment, a.data, i);
    if (!open.length) return [];
    const base: CiteArgs = { uri: doc.uri.toString(), unitIndex: i, anchor: unit.norm };
    const cursor = a.offsets.toCodePoint(doc.offsetAt(range.start));
    const cursorMark = markAt(doc, range.start);
    const out: vscode.CodeAction[] = [];
    const add = (title: string, command: string, args: CiteArgs, preferred = false) => {
      const ca = new vscode.CodeAction(title, CODE_ACTION_KIND);
      ca.command = { title, command, arguments: [args] };
      if (preferred) ca.isPreferred = true;
      out.push(ca);
    };
    open.slice(0, TOP_N).forEach((s, k) => {
      const m = a.segment.suggestions[String(s.id)];
      add(`Cite ${s.key} at end of sentence`, INTERNAL_COMMANDS.citeAtEnd, { ...base, keys: [s.key] }, k === 0);
      if (s.span && m?.so)
        add(`Cite ${s.key} after “${shortSpan(s.span)}”`, INTERNAL_COMMANDS.citeAfterSpan,
          { ...base, keys: [s.key], span: s.span });
      add(`Cite ${s.key} at cursor`, INTERNAL_COMMANDS.citeAtCursor, { ...base, keys: [s.key], cursor, cursorMark });
    });
    if (open.length > TOP_N)
      add(`More citation suggestions (${open.length - TOP_N} more)…`, INTERNAL_COMMANDS.citeMore, { ...base, cursor, cursorMark });
    return out;
  }

  // ------------------------------------------------------------------------------------------ events

  analyseVisible(forceData = false): void {
    const docs = new Set(vscode.window.visibleTextEditors.map((e) => e.document));
    for (const d of docs) void this.analyse(d, forceData);
  }

  debug(uri?: string): MarksDebug | undefined {
    const doc = uri ? vscode.workspace.textDocuments.find((d) => d.uri.toString() === uri)
      : vscode.window.activeTextEditor?.document;
    if (!doc) return undefined;
    const d = this.drawn.get(doc.uri.toString());
    const a = this.deps.state.getAnalysis(doc.uri);
    return d ? { ...d, docVersion: doc.version, states: a ? unitStates(a.segment, a.data) : undefined }
      : { docVersion: doc.version, units: 0, lines: { open: [], needs: [], engine: [], done: [] }, spans: [] };
  }
}

export function register(ctx: vscode.ExtensionContext, deps: Deps): void {
  const m = new EditorMarks(ctx, deps);
  const C = INTERNAL_COMMANDS;
  ctx.subscriptions.push(
    m,
    vscode.commands.registerCommand("citeditor.refreshDocument", async () => {
      const doc = vscode.window.activeTextEditor?.document;
      if (!doc || !deps.server.fileFor(doc)) return false;
      return !!(await m.analyse(doc, true));
    }),
    vscode.commands.registerCommand("citeditor.nextSentence", () => m.move(1)),
    vscode.commands.registerCommand("citeditor.prevSentence", () => m.move(-1)),
    vscode.commands.registerCommand("citeditor.nextOpenSentence", () => m.move(1, true)),
    vscode.commands.registerCommand(C.nextOpen, () => m.move(1, true)),
    vscode.commands.registerCommand(C.citeAtEnd, (args?: CiteArgs) => m.cite("end", args ?? {})),
    vscode.commands.registerCommand(C.citeAtCursor, (args?: CiteArgs) => m.cite("cursor", args ?? {})),
    vscode.commands.registerCommand(C.citeAfterSpan, (args?: CiteArgs) => m.cite("span", args ?? {})),
    vscode.commands.registerCommand(C.citeMore, (args?: CiteArgs & { mode?: CiteMode }) => m.citeMore(args ?? {})),
    vscode.commands.registerCommand(C.debug, async (uri?: string, opts?: { analyse?: boolean }) => {
      if (opts?.analyse) {
        const doc = uri ? vscode.workspace.textDocuments.find((d) => d.uri.toString() === uri)
          : vscode.window.activeTextEditor?.document;
        if (doc) await m.fresh(doc);
      }
      return m.debug(uri);
    }),
    vscode.languages.registerCodeActionsProvider({ language: "latex", scheme: "file" }, {
      provideCodeActions: (doc, range) => m.codeActions(doc, range),
    }, { providedCodeActionKinds: [CODE_ACTION_KIND] }),

    vscode.workspace.onDidChangeTextDocument((e) => {
      if (e.contentChanges.length) m.schedule(e.document);
    }),
    vscode.workspace.onDidCloseTextDocument((doc) => {
      deps.state.deleteAnalysis(doc.uri);
      const cur = deps.state.current;
      if (cur && cur.uri.toString() === doc.uri.toString()) deps.state.setCurrent(undefined);
    }),
    vscode.window.onDidChangeVisibleTextEditors((eds) => {
      for (const ed of eds) {
        const a = deps.state.getAnalysis(ed.document.uri);
        if (a && a.docVersion === ed.document.version) m.render(ed.document); // new editor objects need decorations
        else void m.analyse(ed.document);
      }
    }),
    vscode.window.onDidChangeActiveTextEditor((ed) => {
      if (!ed || ed.document.uri.scheme !== "file") return; // output panel, webview focus, ...
      if (!deps.server.fileFor(ed.document)) {
        if (ed.document.languageId === "latex" || deps.state.current) deps.state.setCurrent(undefined);
        return;
      }
      if (deps.state.getAnalysis(ed.document.uri)) m.updateCurrent(ed, true);
      else void m.analyse(ed.document);
    }),
    vscode.window.onDidChangeTextEditorSelection((e) => {
      if (e.textEditor === vscode.window.activeTextEditor) m.updateCurrent(e.textEditor);
    }),
    deps.state.onDidChangeVersion(() => {
      for (const doc of vscode.workspace.textDocuments)
        if (deps.state.getAnalysis(doc.uri)) void m.analyse(doc, true);
      m.analyseVisible(true);
    }),
    deps.state.onDidChangeServer((s) => {
      if (s === "ready") m.analyseVisible(true);
    }),
  );
  if (deps.state.serverStatus === "ready") m.analyseVisible(true);
}
