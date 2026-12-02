/**
 * Feature D — bib + search.
 *
 *  - Save hook: on save of a chapter document (VS Code wrote the file) POST /api/bib/sync {name, text}: the bib
 *    step of the web UI's /api/save (persist cited statuses + append missing bib entries), never writing the .tex.
 *    Quiet like the web UI's auto-save: a notification only when entries were added or a new problem appears.
 *  - citeditor.pasteBibtex: BibTeX text (selection, argument, or a scratch editor) -> /api/bib/paste/preview ->
 *    pick entries + edit keys -> /api/bib/paste/add -> optional cite at end of sentence / at cursor.
 *  - citeditor.searchPool: QuickPick with live /api/search results (key / author / title / text); per item: cite at
 *    end, cite at cursor, add as suggestion card, show BibTeX.
 *  - citeditor.analyseSelection: /api/live/selection for the editor selection, results in the same QuickPick.
 *  - citeditor.addMissingBib: /api/bib/sync for the current chapter buffer, always reports.
 *
 * Never calls /api/save (it writes the .tex). Citing goes through /api/cite and a WorkspaceEdit.
 * Test hooks: executeCommand("citeditor._bibSearchHooks") returns the live `hooks` object (UI can be replaced).
 */
import * as vscode from "vscode";
import type { SearchResult, Unit } from "../api";
import { Deps } from "../deps";
import { currentOffset, DocMark, markAt } from "../docChanges";
import { OffsetMap } from "../offsets";
import { rangeOf } from "../state";
import {
  authorsShort, bibSummary, BibSyncResponse, looksLikeBibtex, passages, quietRule, resultRow, SerialQueue, validKey,
} from "./bibSearchCore";

export const COMMANDS = ["citeditor.searchPool", "citeditor.analyseSelection", "citeditor.pasteBibtex",
  "citeditor.addMissingBib"];
export const HOOKS_COMMAND = "citeditor._bibSearchHooks";

// ------------------------------------------------------------------------------------------------ types

export interface PasteItem {
  orig_key?: string;
  key: string;
  entry: string;
  title?: string;
  year?: string;
  doi?: string | null;
  duplicate_of?: string | null;
  pool_key?: string | null;
  pool_pdf?: boolean;
  removed_chars?: string;
  error?: string;
}

export type CiteMode = "none" | "end" | "cursor";
export type SearchAction = "end" | "cursor" | "suggest" | "bib";

/** Where a cite goes: the chapter editor that was active when the command started. */
export interface Target {
  uri: vscode.Uri;
  file: string;
  /** the cursor when the command started (for display; the cite uses `mark`, moved through later edits) */
  pos: vscode.Position;
  mark?: DocMark;
}

export interface SyncRecord {
  file: string;
  uri: string;
  result?: BibSyncResponse;
  error?: string;
  notified?: string;
}

export interface Notice {
  kind: "info" | "warning" | "error";
  message: string;
}

/** Interactive steps; tests replace them through the hooks object. */
export interface BibUi {
  /** multi-line BibTeX input; undefined = cancelled */
  pasteText(): Promise<string | undefined>;
  /** which preview entries to use (duplicates may be chosen to cite the existing key) */
  pickEntries(items: PasteItem[]): Promise<PasteItem[] | undefined>;
  /** edit the proposed key of an entry; undefined = cancelled */
  editKey(item: PasteItem): Promise<string | undefined>;
  /** after adding: only add / cite at end / cite at cursor */
  pickCiteMode(keys: string[], canCite: boolean): Promise<CiteMode | undefined>;
  /** action for an accepted search result */
  pickAction(r: SearchResult, canCite: boolean): Promise<SearchAction | undefined>;
  notify(kind: Notice["kind"], message: string, ...buttons: string[]): Thenable<string | undefined>;
}

// ------------------------------------------------------------------------------------------------ default UI

const PASTE_HEADER = "% Paste one or more BibTeX entries below, then click \"Check\" in the notification.\n" +
  "% (Lines starting with % are ignored. Close this editor to cancel.)\n\n";

const defaultUi: BibUi = {
  async pasteText() {
    let clip = "";
    try {
      clip = await vscode.env.clipboard.readText();
    } catch {
      /* clipboard not available */
    }
    const doc = await vscode.workspace.openTextDocument({
      language: "bibtex", content: PASTE_HEADER + (looksLikeBibtex(clip) ? clip : ""),
    });
    await vscode.window.showTextDocument(doc, { preview: false });
    const closed = new Promise<undefined>((resolve) => {
      const sub = vscode.workspace.onDidCloseTextDocument((d) => {
        if (d === doc) { sub.dispose(); resolve(undefined); }
      });
    });
    const choice = await Promise.race([
      vscode.window.showInformationMessage("citeditor: paste the BibTeX into the new editor, then click Check.",
        "Check", "Cancel"),
      closed,
    ]);
    const text = doc.getText().split("\n").filter((l) => !/^\s*%/.test(l)).join("\n");
    if (!doc.isClosed) {
      await vscode.window.showTextDocument(doc);
      await vscode.commands.executeCommand("workbench.action.revertAndCloseActiveEditor");
    }
    return choice === "Check" ? text : undefined;
  },

  async pickEntries(items) {
    const picks = items.map((it) => ({
      label: it.duplicate_of ? `$(check) ${it.duplicate_of}` : it.key,
      description: `${it.title || ""}${it.year ? ` (${it.year})` : ""}`,
      detail: it.duplicate_of ? `Already in your bib as ${it.duplicate_of}: nothing is added; choose it to cite ${it.duplicate_of}.`
        : (it.pool_key ? `In the refengine pool as ${it.pool_key} (${it.pool_pdf ? "PDF available" : "no PDF → keywords = {nopdf}"}).`
          : "New paper (not in the pool) → keywords = {nopdf}.") +
          (it.orig_key && it.orig_key !== it.key ? ` Pasted key: ${it.orig_key}.` : "") +
          (it.removed_chars ? ` Removed characters LaTeX cannot set: ${it.removed_chars}.` : ""),
      picked: !it.duplicate_of,
      item: it,
    }));
    const r = await vscode.window.showQuickPick(picks, {
      canPickMany: true, title: `Add BibTeX · ${items.length} entr${items.length === 1 ? "y" : "ies"}`,
      placeHolder: "Tick the entries to add (you can edit each key next)", ignoreFocusOut: true,
    });
    return r?.map((p) => p.item);
  },

  async editKey(item) {
    return vscode.window.showInputBox({
      title: `Key for “${(item.title || item.key).slice(0, 80)}”`, value: item.key, ignoreFocusOut: true,
      prompt: item.pool_key ? `pool key: ${item.pool_key}` : "proposed: FirstAuthorYear", validateInput: validKey,
    });
  },

  async pickCiteMode(keys, canCite) {
    const opts: (vscode.QuickPickItem & { mode: CiteMode })[] = [
      { label: "Only add to references.bib", mode: "none" },
      ...(canCite ? [
        { label: `Cite ${keys.join(", ")} at the end of the current sentence`, mode: "end" as CiteMode },
        { label: `Cite ${keys.join(", ")} at the cursor`, mode: "cursor" as CiteMode },
      ] : []),
    ];
    if (opts.length === 1) return "none";
    return (await vscode.window.showQuickPick(opts, { title: "After adding", ignoreFocusOut: true }))?.mode;
  },

  async pickAction(r, canCite) {
    const opts: (vscode.QuickPickItem & { a: SearchAction })[] = [
      ...(canCite ? [
        { label: "$(quote) Cite at end of sentence", a: "end" as SearchAction },
        { label: "$(debug-step-into) Cite at cursor", a: "cursor" as SearchAction },
        { label: "$(add) Add as suggestion to the sentence", a: "suggest" as SearchAction },
      ] : []),
      { label: "$(book) Show BibTeX entry", a: "bib" },
    ];
    return (await vscode.window.showQuickPick(opts, { title: `${r.key}: ${r.title ?? ""}` }))?.a;
  },

  notify(kind, message, ...buttons) {
    const f = kind === "error" ? vscode.window.showErrorMessage : kind === "warning" ? vscode.window.showWarningMessage
      : vscode.window.showInformationMessage;
    return f(message, ...buttons);
  },
};

// ------------------------------------------------------------------------------------------------ hooks

export interface SearchSessionHandle {
  pick: vscode.QuickPick<ResultItem>;
  results: SearchResult[];
  query(q: string): Promise<void>;
  /** run an item action as the buttons/accept would */
  act(r: SearchResult, a: SearchAction): Promise<unknown>;
  done: Promise<unknown>;
}

export const hooks = {
  ui: { ...defaultUi } as BibUi,
  defaultUi,
  syncs: [] as SyncRecord[],
  notices: [] as Notice[],
  /** the QuickPick session of the last searchPool / analyseSelection */
  search: undefined as SearchSessionHandle | undefined,
  /** per-file last problem note (quiet rule) */
  lastNote: new Map<string, string>(),
  idle: async () => undefined as void,
  /** debounce of live search typing (ms) */
  debounceMs: 200,
};

// ------------------------------------------------------------------------------------------------ register

export function register(ctx: vscode.ExtensionContext, deps: Deps): void {
  const { api, server, state, output } = deps;
  const log = (m: string) => output.appendLine(`[bib] ${m}`);
  const notify = (kind: Notice["kind"], message: string, ...buttons: string[]) => {
    hooks.notices.push({ kind, message });
    return hooks.ui.notify(kind, message, ...buttons);
  };

  /** fetch /api/state so the version poller's listeners (cards, diagnostics) refresh now */
  const refreshVersion = async () => {
    try {
      state.setVersion((await api.state()).version);
    } catch {
      /* server gone */
    }
  };

  // ---------------------------------------------------------------- save hook
  const queue = new SerialQueue<vscode.TextDocument, SyncRecord>(async (file, doc) => {
    const rec: SyncRecord = { file, uri: doc.uri.toString() };
    try {
      const r = await api.post<BibSyncResponse>("/api/bib/sync", { name: file, text: doc.getText() },
        { timeoutMs: 120000 });
      rec.result = r;
      const q = quietRule(r.bib, hooks.lastNote.get(file));
      hooks.lastNote.set(file, q.note);
      if (q.notify) {
        rec.notified = `Saved ${file}${bibSummary(r.bib)}`;
        void notify(q.bad ? "warning" : "info", `citeditor: ${rec.notified}`);
      }
      if (r.bib.added?.length) log(`appended ${r.bib.added.map((a) => a.key).join(", ")} (save of ${file})`);
      await refreshVersion();
    } catch (e) {
      rec.error = (e as Error).message;
      log(`bib sync after saving ${file} failed: ${rec.error}`);
    }
    hooks.syncs.push(rec);
    return rec;
  });
  hooks.idle = () => queue.idle();

  ctx.subscriptions.push(vscode.workspace.onDidSaveTextDocument((doc) => {
    const file = server.fileFor(doc);
    if (!file || state.serverStatus !== "ready") return;
    void queue.submit(file, doc);
  }));

  ctx.subscriptions.push(vscode.commands.registerCommand("citeditor.addMissingBib", async () => {
    const ed = vscode.window.activeTextEditor;
    const file = ed && server.fileFor(ed.document);
    if (!ed || !file) {
      void notify("warning", "citeditor: open a chapter file first.");
      return undefined;
    }
    try {
      const r = await api.post<BibSyncResponse>("/api/bib/sync", { name: file, text: ed.document.getText() },
        { timeoutMs: 120000 });
      hooks.lastNote.set(file, quietRule(r.bib, undefined).note);
      const s = bibSummary(r.bib);
      void notify(quietRule(r.bib, undefined).bad ? "warning" : "info",
        `citeditor: ${file}${s || " · every cited key is in the bib"}`);
      await refreshVersion();
      return r;
    } catch (e) {
      void notify("error", `citeditor: bib check failed: ${(e as Error).message}`);
      return undefined;
    }
  }));

  // ---------------------------------------------------------------- citing / suggestions at the target
  const targetNow = (): Target | undefined => {
    const ed = vscode.window.activeTextEditor;
    const file = ed && server.fileFor(ed.document);
    return ed && file ? { uri: ed.document.uri, file, pos: ed.selection.active, mark: markAt(ed.document, ed.selection.active) }
      : undefined;
  };

  /** the unit (sentence) at the target: A's current sentence when it matches, else the analysis, else /api/segment */
  const unitAt = async (doc: vscode.TextDocument, t: Target): Promise<Unit | undefined> => {
    const cur = state.current;
    if (cur && cur.uri.toString() === t.uri.toString() && cur.range.contains(t.pos)) return cur.unit;
    let units: Unit[] | undefined;
    let offs: OffsetMap;
    const an = state.getAnalysis(t.uri);
    if (an && an.docVersion === doc.version) {
      units = an.segment.units;
      offs = an.offsets;
    } else {
      const text = doc.getText();
      units = (await api.segment(t.file, text)).units;
      offs = new OffsetMap(text);
    }
    const cp = offs.toCodePoint(doc.offsetAt(t.pos));
    const k = units.findIndex((u) => u.start <= cp && cp <= u.end);
    if (k >= 0) return units[k];
    return units.find((u) => u.start > cp) ?? units[units.length - 1];
  };

  const cite = async (t: Target, keys: string[], mode: "end" | "cursor"): Promise<boolean> => {
    const doc = await vscode.workspace.openTextDocument(t.uri);
    const text = doc.getText();
    const v0 = doc.version;
    const offs = new OffsetMap(text);
    // the QuickPick may have been open for a while: move the remembered cursor through the edits made meanwhile
    const u16 = t.mark ? currentOffset(doc, t.mark) : doc.offsetAt(doc.validatePosition(t.pos));
    if (u16 === undefined) {
      void notify("warning", "citeditor: the text at the cursor was edited meanwhile; place the cursor again.");
      return false;
    }
    const pos = doc.positionAt(u16);
    const cp = offs.toCodePoint(u16);
    const body: Record<string, unknown> = { name: t.file, text, keys, mode, start: cp, cursor: cp };
    const cur = state.current;
    if (mode === "end" && cur && cur.uri.toString() === t.uri.toString() && cur.range.contains(pos)) {
      body.anchor = cur.anchor;
      body.start = offs.toCodePoint(doc.offsetAt(cur.range.start));
    }
    let r;
    try {
      r = await api.cite(body as never);
    } catch (e) {
      void notify("error", `citeditor: cite failed: ${(e as Error).message}`);
      return false;
    }
    if (doc.version !== v0) {
      void notify("warning", "citeditor: the document changed while citing; try again.");
      return false;
    }
    const edit = r.edit;
    if (!edit) {
      // /api/cite returns edit: null when the keys are already in the \cite there
      void notify("info", `citeditor: ${keys.join(", ")} already cited there.`);
      return false;
    }
    const range = rangeOf(doc, offs, edit.from, edit.to);
    const we = new vscode.WorkspaceEdit();
    we.replace(doc.uri, range, edit.text);
    const ok = await vscode.workspace.applyEdit(we);
    if (ok) {
      const ed = vscode.window.visibleTextEditors.find((e) => e.document === doc);
      if (ed) {
        const end = doc.positionAt(offs.toUtf16(edit.from) + edit.text.length);
        ed.selection = new vscode.Selection(end, end);
      }
      vscode.window.setStatusBarMessage(`citeditor: cited ${keys.join(", ")}`, 3000);
    }
    return ok;
  };

  const addSuggestion = async (t: Target, r: SearchResult, query: string) => {
    const doc = await vscode.workspace.openTextDocument(t.uri);
    const u = await unitAt(doc, t);
    if (!u) {
      void notify("warning", "citeditor: no sentence at the cursor.");
      return undefined;
    }
    const p = passages(r)[0];
    const x = await api.addSuggestion({
      name: t.file, anchor: u.norm, line: u.line, query,
      result: { ...r, authors: authorsShort(r.authors), quote: p?.text, page: p?.page ?? undefined } as never,
    });
    void notify("info", x.duplicate
      ? `citeditor: ${r.key} is already suggested for this sentence (${x.source}${x.status && x.status !== "open" ? ", " + x.status : ""}).`
      : `citeditor: ${r.key} added as a suggestion to line ${u.line}.`);
    await refreshVersion();
    return x;
  };

  const showBib = async (key: string) => {
    const e = await api.bibEntry(key);
    const doc = await vscode.workspace.openTextDocument({
      language: "bibtex",
      content: `% ${key}: ${e.in_bib ? "in the thesis bib" : e.staged ? "staged in additions.bib" : "not in the thesis bib"}` +
        ` (source: ${e.origin ?? "none"})\n${e.bibtex ?? "% no BibTeX available"}\n`,
    });
    await vscode.window.showTextDocument(doc, { preview: true, viewColumn: vscode.ViewColumn.Beside });
    return e;
  };

  // ---------------------------------------------------------------- search QuickPick
  const runAction = async (t: Target | undefined, r: SearchResult, a: SearchAction, query: string) => {
    if (a === "bib") return showBib(r.key);
    if (!t) {
      void notify("warning", "citeditor: open a chapter file and place the cursor first.");
      return undefined;
    }
    if (a === "suggest") return addSuggestion(t, r, query);
    return cite(t, [r.key], a);
  };

  const BTN_CURSOR: vscode.QuickInputButton = { iconPath: new vscode.ThemeIcon("debug-step-into"), tooltip: "Cite at cursor" };
  const BTN_SUGGEST: vscode.QuickInputButton = { iconPath: new vscode.ThemeIcon("add"), tooltip: "Add as suggestion to the sentence" };
  const BTN_BIB: vscode.QuickInputButton = { iconPath: new vscode.ThemeIcon("book"), tooltip: "Show BibTeX entry" };

  const openSearch = (opts: { query?: string; fixed?: SearchResult[]; title?: string; live: boolean }) => {
    const t = targetNow();
    const pick = vscode.window.createQuickPick<ResultItem>();
    pick.title = opts.title ?? "citeditor: search the reference pool (key, author, title, text)";
    pick.placeholder = "Type a citation key, an author, title words or a statement…";
    pick.matchOnDescription = true;
    pick.matchOnDetail = true;
    pick.ignoreFocusOut = false;
    let seq = 0;
    let timer: NodeJS.Timeout | undefined;
    let lastQuery = opts.query ?? "";
    const session: SearchSessionHandle = {
      pick, results: [],
      async query(q: string) {
        lastQuery = q;
        const my = ++seq;
        if (q.trim().length < 2) {
          session.results = [];
          pick.items = [];
          return;
        }
        pick.busy = true;
        try {
          const r = await api.search(q.trim(), 15);
          if (my !== seq) return;
          setItems(r.results, `${r.results.length} papers · ${r.mode}`);
        } catch (e) {
          if (my === seq) pick.title = `search failed: ${(e as Error).message}`;
        } finally {
          if (my === seq) pick.busy = false;
        }
      },
      act: (r, a) => runAction(t, r, a, lastQuery),
      done: undefined as unknown as Promise<unknown>,
    };
    const setItems = (results: SearchResult[], info: string) => {
      session.results = results;
      pick.items = results.map((r) => ({ ...resultRow(r), alwaysShow: true, result: r,
        buttons: t ? [BTN_CURSOR, BTN_SUGGEST, BTN_BIB] : [BTN_BIB] }));
      pick.title = `${opts.title ?? "citeditor search"} · ${info}${t ? ` · actions apply to ${t.file}:${t.pos.line + 1}` : ""}`;
    };
    session.done = new Promise<unknown>((resolve) => {
      let result: unknown;
      let acting = false;
      pick.onDidChangeValue((v) => {
        if (!opts.live) return;
        if (timer) clearTimeout(timer);
        timer = setTimeout(() => void session.query(v), hooks.debounceMs);
      });
      pick.onDidTriggerItemButton(async (e) => {
        const a: SearchAction = e.button === BTN_CURSOR ? "cursor" : e.button === BTN_SUGGEST ? "suggest" : "bib";
        acting = true;
        pick.hide();
        try {
          result = { action: a, key: e.item.result.key, value: await session.act(e.item.result, a) };
        } finally {
          resolve(result);
        }
      });
      pick.onDidAccept(async () => {
        const it = pick.selectedItems[0] ?? pick.activeItems[0];
        if (!it) return;
        acting = true;
        pick.hide();
        try {
          const a = await hooks.ui.pickAction(it.result, !!t);
          result = a ? { action: a, key: it.result.key, value: await session.act(it.result, a) } : undefined;
        } catch (e) {
          void notify("error", `citeditor: ${(e as Error).message}`);
        } finally {
          resolve(result);
        }
      });
      pick.onDidHide(() => {
        if (timer) clearTimeout(timer);
        pick.dispose();
        if (!acting) resolve(undefined);
      });
    });
    hooks.search = session;
    if (opts.fixed) setItems(opts.fixed, `${opts.fixed.length} papers`);
    if (opts.query) {
      pick.value = opts.query;
      if (opts.live) void session.query(opts.query);
    }
    pick.show();
    return session;
  };

  ctx.subscriptions.push(vscode.commands.registerCommand("citeditor.searchPool", async (arg?: { query?: string }) => {
    let q = arg?.query;
    if (q === undefined) {
      const ed = vscode.window.activeTextEditor;
      const sel = ed && !ed.selection.isEmpty ? ed.document.getText(ed.selection).trim() : "";
      if (sel && sel.length <= 200 && !sel.includes("\n")) q = sel;
    }
    return openSearch({ query: q, live: true }).done;
  }));

  ctx.subscriptions.push(vscode.commands.registerCommand("citeditor.analyseSelection", async () => {
    const ed = vscode.window.activeTextEditor;
    const t = targetNow();
    if (!ed || !t || ed.selection.isEmpty) {
      void notify("warning", "citeditor: select part of a sentence in a chapter file first.");
      return undefined;
    }
    const selection = ed.document.getText(ed.selection).replace(/\s+/g, " ").trim();
    let sentence = selection;
    try {
      const u = await unitAt(ed.document, { ...t, pos: ed.selection.start });
      if (u) sentence = u.plain;
    } catch {
      /* selection only */
    }
    let res;
    try {
      res = await vscode.window.withProgress({ location: vscode.ProgressLocation.Window, title: "citeditor: analysing selection" },
        () => api.liveSelection(selection, sentence, 8));
    } catch (e) {
      void notify("error", `citeditor: selection analysis failed: ${(e as Error).message}`);
      return undefined;
    }
    return openSearch({ fixed: res.results, live: false, query: undefined,
      title: `citeditor: references for “${selection.slice(0, 60)}${selection.length > 60 ? "…" : ""}”` }).done;
  }));

  // ---------------------------------------------------------------- paste BibTeX
  ctx.subscriptions.push(vscode.commands.registerCommand("citeditor.pasteBibtex", async (arg?: { text?: string }) => {
    const t = targetNow();
    let text = arg?.text;
    if (text === undefined) {
      const ed = vscode.window.activeTextEditor;
      const sel = ed && !ed.selection.isEmpty ? ed.document.getText(ed.selection) : "";
      text = looksLikeBibtex(sel) ? sel : await hooks.ui.pasteText();
    }
    if (!text?.trim()) return { cancelled: true };
    let items: PasteItem[];
    try {
      items = (await api.bibPastePreview(text)).items as unknown as PasteItem[];
    } catch (e) {
      void notify("error", `citeditor: BibTeX check failed: ${(e as Error).message}`);
      return { error: (e as Error).message };
    }
    for (const it of items.filter((i) => i.error)) void notify("warning", `citeditor: ${it.orig_key}: ${it.error}`);
    const ok = items.filter((i) => !i.error);
    if (!ok.length) {
      void notify("error", "citeditor: no BibTeX entry found in the pasted text.");
      return { items, added: [] };
    }
    const chosen = await hooks.ui.pickEntries(ok);
    if (!chosen?.length) return { items, cancelled: true };
    const payload: { key: string; entry: string; pool_key?: string | null }[] = [];
    const dupKeys: string[] = [];
    for (const it of chosen) {
      if (it.duplicate_of) {
        dupKeys.push(it.duplicate_of);
        continue;
      }
      const k = await hooks.ui.editKey(it);
      if (k === undefined) return { items, cancelled: true };
      payload.push({ key: k.trim(), entry: it.entry, pool_key: it.pool_key });
    }
    let res: { added: string[]; refused?: { key: string; reason: string }[] } = { added: [], refused: [] };
    if (payload.length) {
      try {
        res = await api.bibPasteAdd(payload) as typeof res;
      } catch (e) {
        void notify("error", `citeditor: adding failed: ${(e as Error).message}`);
        return { items, error: (e as Error).message };
      }
    }
    const refused = res.refused ?? [];
    if (refused.length) void notify("warning", `citeditor: not added: ${refused.map((x) => `${x.key} (${x.reason})`).join(", ")}`);
    if (res.added.length) log(`pasted ${res.added.join(", ")}`);
    await refreshVersion();
    const toCite = [...res.added, ...dupKeys];
    let cited: CiteMode = "none";
    if (toCite.length && (res.added.length || !refused.length)) {
      const mode = await hooks.ui.pickCiteMode(toCite, !!t);
      if (mode && mode !== "none" && t && await cite(t, toCite, mode)) cited = mode;
    }
    if (res.added.length && cited === "none") void notify("info", `citeditor: added to references.bib: ${res.added.join(", ")}`);
    return { items, added: res.added, refused, cited, citedKeys: cited !== "none" ? toCite : [] };
  }));

  // ---------------------------------------------------------------- test hooks
  ctx.subscriptions.push(vscode.commands.registerCommand(HOOKS_COMMAND, () => hooks));
}

export interface ResultItem extends vscode.QuickPickItem {
  result: SearchResult;
}
