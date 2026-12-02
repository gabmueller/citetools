/**
 * Feature C — hover, diagnostics and quick fixes for \cite keys.
 *
 *  - Hover on a key inside \cite{...}: title, authors, year, venue, whether a thesis bib file has the key, the
 *    reviewed quote (+ page) of a suggestion for this key in this sentence, links (PDF, DOI, arXiv, BibTeX).
 *  - Diagnostics (warning, source "citeditor"): cited keys that no thesis bib file has.
 *  - Quick fixes: "Did you mean <bib key>?" (edit distance, or the same paper under its bib key), "Add bib entry
 *    for <key>" (when the pool / refengine / staged bib can supply one), "Resolve to <pool key>".
 *  - Updates on edits (debounced), on bib file changes, on server data version changes and server restarts.
 *
 * Key facts come from POST /api/bib/keys (read-only, App.key_info). Adding an entry goes through the bib-only
 * POST /api/bib/add-missing (feature D) with a fallback to /api/bib/append; the .tex is never written by the
 * server, quick-fix edits are WorkspaceEdits in the editor.
 */
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import { ApiError, DataResponse, SegmentResponse } from "../api";
import { Deps } from "../deps";
import { OffsetMap } from "../offsets";
import { CiteOcc, diagnosticMessage, fixesFor, KeyInfo, parseCites } from "./citeKeys";

export { parseCites, fixesFor } from "./citeKeys";

export const COMMANDS = ["citeditor.showBibEntry", "citeditor.refreshDiagnostics"];
/** internal command used by the "Add bib entry" quick fix (not in the palette) */
export const ADD_BIB_COMMAND = "citeditor._addBibEntryForKey";
export const DIAGNOSTIC_SOURCE = "citeditor";
export const DIAGNOSTIC_CODE = "missing-bib-key";
const DEBOUNCE_MS = 400;

// ------------------------------------------------------------------------------------------------ feature

interface SentenceData {
  version: number;
  text: string;
  offsets: OffsetMap;
  segment: SegmentResponse;
  data: DataResponse;
}

/** Test hook: the live controller of this feature (set by register). */
export let controller: HoverDiagnostics | undefined;

export class HoverDiagnostics implements vscode.Disposable {
  readonly diagnostics = vscode.languages.createDiagnosticCollection(DIAGNOSTIC_SOURCE);
  /** key -> facts from the server; cleared when the bib or the server data changes */
  readonly info = new Map<string, KeyInfo>();
  private readonly timers = new Map<string, NodeJS.Timeout>();
  private readonly seq = new Map<string, number>();
  private readonly retries = new Map<string, number>();
  private readonly sentences = new Map<string, Promise<SentenceData | undefined>>();
  private readonly disposables: vscode.Disposable[] = [];
  private bibWatcher: vscode.FileSystemWatcher | undefined;
  private bibDir = "";
  /** resolves after every refresh that is currently queued/running (tests) */
  private pending = new Set<Promise<void>>();

  constructor(private readonly deps: Deps) {}

  log(msg: string): void {
    this.deps.output.appendLine(`[hover/diagnostics] ${msg}`);
  }

  /** LaTeX files of the thesis only (other LaTeX projects are not checked against the thesis bib). */
  isTarget = (doc: vscode.TextDocument): boolean => doc.languageId === "latex" && this.deps.server.inThesis(doc);

  // ---- key facts
  async keyInfo(keys: string[], depth = 0): Promise<Map<string, KeyInfo>> {
    this.checkBibFiles();
    const want = [...new Set(keys)].filter((k) => !this.info.has(k));
    if (want.length) {
      const gen = this.generation;
      const r = await this.deps.api.post<{ keys: Record<string, KeyInfo> }>("/api/bib/keys", { keys: want });
      // an answer computed before an invalidation (bib changed meanwhile) is not cached
      if (gen === this.generation) for (const [k, v] of Object.entries(r.keys)) this.info.set(k, v);
      else if (depth < 3) return this.keyInfo(keys, depth + 1);
      else return new Map(Object.entries(r.keys)); // keeps being invalidated: answer uncached, the next refresh corrects
    }
    const out = new Map<string, KeyInfo>();
    for (const k of keys) {
      const v = this.info.get(k);
      if (v) out.set(k, v);
    }
    return out;
  }

  /** all = false: keep facts of keys the bib has (bib edits are caught by the file watcher, which drops all). */
  invalidate(all = true): void {
    this.generation++;
    if (all) this.info.clear();
    else for (const [k, v] of [...this.info]) if (!v.in_bib) this.info.delete(k);
    this.sentences.clear();
  }

  // ---- diagnostics
  schedule(doc: vscode.TextDocument, delay = DEBOUNCE_MS): void {
    if (!this.isTarget(doc)) return;
    const id = doc.uri.toString();
    clearTimeout(this.timers.get(id));
    this.timers.set(id, setTimeout(() => {
      this.timers.delete(id);
      void this.refresh(doc);
    }, delay));
  }

  refresh(doc: vscode.TextDocument): Promise<void> {
    const p = this.doRefresh(doc).finally(() => this.pending.delete(p));
    this.pending.add(p);
    return p;
  }

  private async doRefresh(doc: vscode.TextDocument): Promise<void> {
    if (!this.isTarget(doc) || doc.isClosed) return;
    const id = doc.uri.toString();
    const n = (this.seq.get(id) ?? 0) + 1;
    this.seq.set(id, n);
    if (!this.deps.api.ready) return;
    const version = doc.version;
    const occ = parseCites(doc.getText());
    let info: Map<string, KeyInfo>;
    try {
      info = await this.keyInfo(occ.map((o) => o.key));
    } catch (e) {
      this.log(`key check failed: ${(e as Error).message}`);
      // a transient failure (server busy/restarting) must not leave stale diagnostics until the next edit: retry
      const tries = this.retries.get(id) ?? 0;
      if (tries < 5 && this.seq.get(id) === n && !doc.isClosed) {
        this.retries.set(id, tries + 1);
        this.schedule(doc, 500 * 2 ** tries);
      }
      return;
    }
    this.retries.delete(id);
    if (this.seq.get(id) !== n || doc.isClosed || doc.version !== version) return; // a newer refresh supersedes
    const diags: vscode.Diagnostic[] = [];
    for (const o of occ) {
      const i = info.get(o.key);
      if (!i || i.in_bib) continue;
      const d = new vscode.Diagnostic(new vscode.Range(doc.positionAt(o.start), doc.positionAt(o.end)),
        diagnosticMessage(i), vscode.DiagnosticSeverity.Warning);
      d.source = DIAGNOSTIC_SOURCE;
      d.code = DIAGNOSTIC_CODE;
      diags.push(d);
    }
    this.diagnostics.set(doc.uri, diags);
  }

  /** Re-check every open LaTeX document (after a bib change etc.). */
  async refreshAll(invalidate: boolean | "unknown" = true): Promise<number> {
    if (invalidate) this.invalidate(invalidate === true);
    await Promise.all(vscode.workspace.textDocuments.filter(this.isTarget).map((d) => this.refresh(d)));
    let n = 0;
    this.diagnostics.forEach((_u, ds) => (n += ds.length));
    return n;
  }

  /** Wait until no debounce timer or refresh is pending (tests). */
  async idle(): Promise<void> {
    for (let i = 0; i < 200 && (this.timers.size || this.pending.size); i++) {
      if (this.pending.size) await Promise.all([...this.pending]);
      else await new Promise((r) => setTimeout(r, 50));
    }
  }

  watchBib(): void {
    const bib = this.deps.config().bib;
    const dir = bib ? path.dirname(bib) : "";
    if (dir === this.bibDir) return;
    this.bibWatcher?.dispose();
    this.bibDir = dir;
    if (!dir) return;
    // every bib file next to the thesis references.bib (own_publications.bib etc. are loaded too)
    this.bibWatcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(vscode.Uri.file(dir), "*.bib"));
    const onBib = () => this.bibChanged();
    this.bibWatcher.onDidChange(onBib);
    this.bibWatcher.onDidCreate(onBib);
    this.bibWatcher.onDidDelete(onBib);
  }

  private bibTimer: NodeJS.Timeout | undefined;
  /** mtimes of the bib files next to the thesis bib: a change (also one the watcher missed) drops the cache */
  private bibSig = "";
  private generation = 0;
  /** true when the bib files changed since the last check (and the cache was dropped) */
  checkBibFiles(): boolean {
    if (!this.bibDir) return false;
    let sig = "";
    try {
      for (const f of fs.readdirSync(this.bibDir).filter((f) => f.endsWith(".bib")).sort())
        sig += `${f}:${fs.statSync(path.join(this.bibDir, f)).mtimeMs};`;
    } catch {
      return false;
    }
    if (sig === this.bibSig) return false;
    const changed = !!this.bibSig;
    if (changed) this.invalidate(true);
    this.bibSig = sig;
    return changed;
  }

  bibChanged(): void {
    this.log("bib file changed: re-checking cited keys");
    clearTimeout(this.bibTimer);
    this.bibTimer = setTimeout(() => void this.refreshAll(true), 200);
  }

  // ---- hover
  occurrenceAt(doc: vscode.TextDocument, pos: vscode.Position): CiteOcc | undefined {
    const off = doc.offsetAt(pos);
    return parseCites(doc.getText()).find((o) => o.start <= off && off <= o.end);
  }

  /** Segmentation + data for a chapter document: A's published analysis when current, else our own (cached). */
  private async sentenceData(doc: vscode.TextDocument): Promise<SentenceData | undefined> {
    const file = this.deps.server.fileFor(doc);
    if (!file || !this.deps.api.ready) return undefined;
    const a = this.deps.state.getAnalysis(doc.uri);
    if (a && a.docVersion === doc.version)
      return { version: a.docVersion, text: a.text, offsets: a.offsets, segment: a.segment, data: a.data };
    const id = `${doc.uri.toString()}@${doc.version}`;
    let p = this.sentences.get(id);
    if (!p) {
      const text = doc.getText();
      const version = doc.version;
      p = (async () => {
        const [segment, data] = [await this.deps.api.segment(file, text), await this.deps.api.data(file)];
        return { version, text, offsets: new OffsetMap(text), segment, data };
      })().catch((e) => {
        this.log(`segment for hover failed: ${(e as Error).message}`);
        this.sentences.delete(id);
        return undefined;
      });
      for (const k of [...this.sentences.keys()]) if (k.startsWith(doc.uri.toString() + "@")) this.sentences.delete(k);
      this.sentences.set(id, p);
    }
    return p;
  }

  async hover(doc: vscode.TextDocument, pos: vscode.Position): Promise<vscode.Hover | undefined> {
    if (!this.isTarget(doc)) return undefined;
    const o = this.occurrenceAt(doc, pos);
    if (!o || !this.deps.api.ready) return undefined;
    const info = (await this.keyInfo([o.key])).get(o.key);
    if (!info) return undefined;
    const md = new vscode.MarkdownString();
    md.isTrusted = { enabledCommands: ["citeditor.showBibEntry", "citeditor.openPdf"] };
    md.supportHtml = false;
    const esc = (s: string) => s.replace(/[\\`*_{}[\]<>#|]/g, (c) => "\\" + c);
    const clean = (s: string) => s.replace(/[{}]/g, "").replace(/\s+/g, " ").trim();
    md.appendMarkdown(`**${esc(info.key)}**`);
    if (info.title) md.appendMarkdown(` — ${esc(clean(info.title))}`);
    md.appendMarkdown("\n\n");
    const meta: string[] = [];
    if (info.authors?.length) {
      const a = info.authors.map(clean);
      meta.push(esc(a.length > 4 ? `${a.slice(0, 3).join(", ")} et al.` : a.join(", ")));
    }
    if (info.year) meta.push(String(info.year));
    if (info.venue) meta.push(`*${esc(clean(info.venue))}*`);
    if (meta.length) md.appendMarkdown(meta.join(" · ") + "\n\n");
    if (info.in_bib) md.appendMarkdown(`$(check) in ${esc(info.bib_file || "the thesis bib")}`);
    else {
      md.appendMarkdown("$(warning) not in any thesis bib file");
      if (info.staged) md.appendMarkdown(" (staged in additions.bib)");
      else if (info.in_pool) md.appendMarkdown(" (in the reference pool)");
      else if (!info.known) md.appendMarkdown(" (unknown key)");
    }
    md.supportThemeIcons = true;
    md.appendMarkdown("\n\n");

    // reviewed quote for this sentence
    const q = await this.quoteFor(doc, o);
    if (q) {
      md.appendMarkdown(`> “${esc(clean(q.quote ?? ""))}”${q.page ? ` (p. ${q.page})` : ""}\n\n`);
      const how = [q.source, q.verdict, q.confidence].filter(Boolean).join(", ");
      if (how) md.appendMarkdown(`*reviewed for this sentence: ${esc(how)}*\n\n`);
    }

    const links: string[] = [];
    if (info.has_pdf) {   // the configured viewer (built-in tab: at the quote's page, quote highlighted)
      const args = [info.key, q?.page ?? null, q?.quote ?? ""];
      // encodeURIComponent keeps ( ) — a ")" in the quote would end the Markdown link target
      const arg = encodeURIComponent(JSON.stringify(args)).replace(/\(/g, "%28").replace(/\)/g, "%29");
      links.push(`[PDF${q?.page ? ` p.${q.page}` : ""}](command:citeditor.openPdf?${arg})`);
    }
    if (info.doi) links.push(`[DOI](https://doi.org/${encodeURI(info.doi)})`);
    if (info.arxiv) links.push(`[arXiv](https://arxiv.org/abs/${encodeURI(info.arxiv)})`);
    links.push(`[BibTeX](command:citeditor.showBibEntry?${encodeURIComponent(JSON.stringify([info.key]))})`);
    md.appendMarkdown(links.join(" · "));
    return new vscode.Hover(md, new vscode.Range(doc.positionAt(o.start), doc.positionAt(o.end)));
  }

  /** The suggestion with a quote for this key mapped to the sentence the cite is in (reviewed ones first). */
  async quoteFor(doc: vscode.TextDocument, o: CiteOcc) {
    const sd = await this.sentenceData(doc);
    if (!sd) return undefined;
    const cp = sd.offsets.toCodePoint(o.start);
    const unit = sd.segment.units.find((u) => u.start <= cp && cp < u.end) ??
      sd.segment.units.find((u) => u.start <= cp && cp <= u.end);
    if (!unit) return undefined;
    const rank = (src: string) => (src === "review" ? 0 : src === "ideas" ? 1 : 2);
    return sd.data.suggestions
      .filter((s) => (s.key === o.key || s.orig_key === o.key) && s.quote &&
        sd.segment.suggestions[String(s.id)]?.u === unit.idx)
      .sort((a, b) => rank(a.source) - rank(b.source))[0];
  }

  // ---- quick fixes
  async codeActions(doc: vscode.TextDocument, context: vscode.CodeActionContext): Promise<vscode.CodeAction[]> {
    const out: vscode.CodeAction[] = [];
    const ours = context.diagnostics.filter((d) => d.source === DIAGNOSTIC_SOURCE && d.code === DIAGNOSTIC_CODE);
    if (!ours.length || !this.deps.api.ready) return out;
    let infos: Map<string, KeyInfo>;
    try {
      infos = await this.keyInfo(ours.map((d) => doc.getText(d.range)));
    } catch {
      return out;
    }
    for (const d of ours) {
      const key = doc.getText(d.range);
      const info = infos.get(key);
      if (!info) continue;
      for (const f of fixesFor(info)) {
        const a = new vscode.CodeAction(f.title, vscode.CodeActionKind.QuickFix);
        a.diagnostics = [d];
        a.isPreferred = f.preferred;
        if (f.kind === "replace") {
          a.edit = new vscode.WorkspaceEdit();
          a.edit.replace(doc.uri, d.range, f.key);
        } else {
          a.command = { command: ADD_BIB_COMMAND, title: f.title, arguments: [doc.uri, f.key] };
        }
        out.push(a);
      }
    }
    return out;
  }

  /** Append a bib entry for `key` (bib-only endpoint; fallback /api/bib/append). */
  async addBibEntry(uri: vscode.Uri | undefined, key: string): Promise<{ added: string[]; error?: string }> {
    const file = uri ? this.deps.server.fileFor(uri) : undefined;
    let added: string[] = [];
    let error: string | undefined;
    try {
      try {
        const r = await this.deps.api.bibAddMissing(`\\cite{${key}}`, file);
        added = r.added.map((a) => a.key);
        if (r.error) error = r.error;
        else if (!added.length) {
          const same = r.same_as && typeof r.same_as === "object" ? Object.values(r.same_as) : r.same_as ? [r.same_as] : [];
          error = same.length ? `the paper is in the bib as ${same.join(", ")}` : "no source for an entry";
        }
      } catch (e) {
        if (!(e instanceof ApiError && (e.status === 404 || e.status === 405))) throw e;
        // feature D's bib-only endpoint missing on this server: the confirmed single-key append
        const r = await this.deps.api.bibAppend(key);
        if (r.result === "appended") added = [key];
        else error = r.result;
      }
    } catch (e) {
      error = (e as Error).message;
    }
    if (added.length) {
      this.log(`bib: added ${added.join(", ")}`);
      vscode.window.setStatusBarMessage(`citeditor: added ${added.join(", ")} to the bib`, 4000);
    } else void vscode.window.showWarningMessage(`citeditor: no bib entry added for ${key}: ${error}`);
    await this.refreshAll(true);
    return { added, error };
  }

  async showBibEntry(key?: string): Promise<vscode.TextDocument | undefined> {
    if (typeof key !== "string" || !key) {
      const ed = vscode.window.activeTextEditor;
      if (ed) key = this.occurrenceAt(ed.document, ed.selection.active)?.key;
    }
    if (!key)
      key = await vscode.window.showInputBox({ prompt: "Citation key", placeHolder: "e.g. Smith2020" });
    if (!key) return undefined;
    try {
      const r = await this.deps.api.bibEntry(key);
      if (!r.bibtex) {
        void vscode.window.showWarningMessage(`citeditor: no BibTeX for ${key}`);
        return undefined;
      }
      const head = `% ${key}: ${r.in_bib ? "in the thesis bib" : r.staged ? "staged (additions.bib)" : "not in the thesis bib"}` +
        ` — source: ${r.origin ?? "?"}\n`;
      const langs = await vscode.languages.getLanguages();
      const doc = await vscode.workspace.openTextDocument({ content: head + r.bibtex,
        language: langs.includes("bibtex") ? "bibtex" : "plaintext" });
      await vscode.window.showTextDocument(doc, { preview: true, viewColumn: vscode.ViewColumn.Beside, preserveFocus: true });
      return doc;
    } catch (e) {
      void vscode.window.showErrorMessage(`citeditor: ${(e as Error).message}`);
      return undefined;
    }
  }

  dispose(): void {
    for (const t of this.timers.values()) clearTimeout(t);
    clearTimeout(this.bibTimer);
    this.bibWatcher?.dispose();
    this.diagnostics.dispose();
    for (const d of this.disposables) d.dispose();
  }
}

export function register(ctx: vscode.ExtensionContext, deps: Deps): void {
  const c = new HoverDiagnostics(deps);
  controller = c;
  const sel: vscode.DocumentSelector = [{ language: "latex", scheme: "file" }, { language: "latex", scheme: "untitled" }];
  ctx.subscriptions.push(
    c,
    vscode.languages.registerHoverProvider(sel, { provideHover: (doc, pos) => c.hover(doc, pos) }),
    vscode.languages.registerCodeActionsProvider(sel, { provideCodeActions: (doc, _r, context) => c.codeActions(doc, context) },
      { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] }),
    vscode.commands.registerCommand("citeditor.showBibEntry", (key?: string) => c.showBibEntry(key)),
    vscode.commands.registerCommand("citeditor.refreshDiagnostics", () => c.refreshAll(true)),
    vscode.commands.registerCommand(ADD_BIB_COMMAND, (uri: vscode.Uri | undefined, key: string) => c.addBibEntry(uri, key)),
    vscode.workspace.onDidOpenTextDocument((d) => c.schedule(d, 0)),
    vscode.workspace.onDidChangeTextDocument((e) => e.contentChanges.length && c.schedule(e.document)),
    vscode.workspace.onDidCloseTextDocument((d) => c.diagnostics.delete(d.uri)),
    vscode.workspace.onDidSaveTextDocument((d) => {
      if (d.uri.fsPath.endsWith(".bib")) c.bibChanged();
    }),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("citeditor.bib")) c.watchBib();
    }),
    // data changed on the server (bib append, import, ...): re-check the keys no bib had
    deps.state.onDidChangeVersion(() => void c.refreshAll("unknown")),
    deps.state.onDidChangeServer((s) => {
      if (s === "ready") void c.refreshAll(true);
    }),
  );
  c.watchBib();
  // file watchers can coalesce or drop events (two writes in quick succession): also poll the bib mtimes
  const bibPoll = setInterval(() => {
    if (deps.state.serverStatus === "ready" && c.checkBibFiles()) {
      c.log("bib files changed (mtime): re-checking cited keys");
      void c.refreshAll(false);
    }
  }, 2000);
  ctx.subscriptions.push({ dispose: () => clearInterval(bibPoll) });
  if (deps.state.serverStatus === "ready") void c.refreshAll(true);
}
