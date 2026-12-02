/**
 * Regression tests from the review (correctness of edits and offset mapping). Each test drives the real extension and
 * asserts what a user would expect. B1/E1/S2: remembered positions are moved through later edits; B2: undo clears the
 * panel's cited state; S1: edit null (already cited) handled; M1: span highlights in UTF-16; probes 1/2.
 */
import * as assert from "assert";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import type { SearchResult, SegmentResponse, Suggestion, Unit } from "../../../src/api";
import type { CiteditorExports } from "../../../src/extension";
import type { hooks as BibHooks } from "../../../src/features/bibSearch";
import type { CiteResult } from "../../../src/features/editorMarks";
import type { SidebarController } from "../../../src/features/sidebar";
import { OffsetMap } from "../../../src/offsets";
import { activate, CHAPTERS, openChapter, sleep, waitFor } from "../helpers";

const FILE = "02.tex";
type Hooks = typeof BibHooks;

suite("edits: positions survive edits, offsets, null edits", function () {
  this.timeout(120000);
  let x: CiteditorExports;
  let ctl: SidebarController;
  let ed: vscode.TextEditor;
  const used = new Set<string>();
  const doc = () => ed.document;

  interface Snap { text: string; off: OffsetMap; seg: SegmentResponse; sugg: Suggestion[];
    by: Map<number, { s: Suggestion; st: string }[]> }

  async function snap(): Promise<Snap> {
    const text = doc().getText();
    const seg = await x.api.segment(FILE, text);
    const data = await x.api.data(FILE);
    const by: Snap["by"] = new Map();
    for (const s of data.suggestions) {
      const m = seg.suggestions[String(s.id)];
      if (!m || m.u === null) continue;
      if (!by.has(m.u)) by.set(m.u, []);
      by.get(m.u)!.push({ s, st: m.st });
    }
    return { text, off: new OffsetMap(text), seg, sugg: data.suggestions, by };
  }
  function pick(sn: Snap, pred: (u: Unit, l: { s: Suggestion; st: string }[]) => boolean): Unit {
    const u = sn.seg.units.find((u) => u.kind === "sentence" && !u.cites.length && !used.has(u.norm) && u.words >= 6
      && pred(u, sn.by.get(u.idx) ?? []));
    assert.ok(u, "no suitable sentence in the fixture");
    used.add(u.norm);
    return u;
  }
  const posOf = (sn: Snap, cp: number) => doc().positionAt(sn.off.toUtf16(cp));
  const analysed = () => waitFor(() => {
    const a = x.state.getAnalysis(doc().uri);
    return a && a.docVersion === doc().version ? a : undefined;
  }, 20000, "analysis of the current version");
  async function goTo(sn: Snap, u: Unit) {
    await vscode.window.showTextDocument(doc(), { preserveFocus: false });
    ed = vscode.window.activeTextEditor!;
    const p = posOf(sn, u.start + 1);
    ed.selection = new vscode.Selection(p, p);
    await waitFor(() => ctl.current?.anchor === u.norm, 10000, "current sentence");
  }
  /** a comment line inserted at the top of the document (shifts every later offset; touches no sentence) */
  async function editAbove(line = "% review: edit above\n") {
    const we = new vscode.WorkspaceEdit();
    we.insert(doc().uri, new vscode.Position(0, 0), line);
    assert.ok(await vscode.workspace.applyEdit(we));
    await analysed();
    return Array.from(line).length;
  }

  suiteSetup(async () => {
    ed = await openChapter(FILE);
    x = await activate();
    ctl = (await vscode.commands.executeCommand("citeditor._sidebar")) as SidebarController;
    await vscode.commands.executeCommand("citeditor.focusSuggestions");
    await waitFor(() => ctl.received.some((m) => m.type === "ready"), 30000, "webview ready");
    await vscode.window.showTextDocument(doc());
    await analysed();
  });

  suiteTeardown(async () => {
    for (const d of vscode.workspace.textDocuments) if (d.isDirty) {
      await vscode.window.showTextDocument(d);
      await vscode.commands.executeCommand("workbench.action.files.revert");
    }
  });

  test("B1 sidebar 'cite after selection' after an edit elsewhere inserts at the selection end", async () => {
    const sn = await snap();
    const u = pick(sn, (u) => /^[A-Za-z ,]+$/.test(Array.from(sn.text).slice(u.start, u.start + 40).join("")));
    await goTo(sn, u);
    const raw = Array.from(sn.text).slice(u.start, u.end).join("");
    const selText = raw.split(" ").slice(0, 4).join(" ");
    ed.selection = new vscode.Selection(posOf(sn, u.start), posOf(sn, u.start + Array.from(selText).length));
    await waitFor(() => ctl.sel?.anchor === u.norm && ctl.sel.status === "done", 30000, "selection box");
    const shift = await editAbove();
    await waitFor(() => ctl.current?.anchor === u.norm, 10000, "same sentence current after the edit");
    await sleep(1000); // selection listener (700 ms) has run
    // VS Code moved the user's selection with the text: it still covers the same words
    assert.strictEqual(doc().getText(ed.selection), selText);
    const selEnd = doc().offsetAt(ed.selection.end);
    await ctl.handle({ type: "selCite", key: "ReviewSelKey" });
    const t = doc().getText();
    const at = t.indexOf("\\cite{ReviewSelKey}");
    assert.ok(at >= 0, "cite inserted");
    const ctx = JSON.stringify(t.slice(at - 25, at + 25));
    assert.ok(at >= selEnd && at <= selEnd + 1,
      `cite should follow the selected words (expected at ${selEnd}, got ${at}, ${selEnd - at} chars early; edit shifted by ${shift}): ${ctx}`);
  });

  test("B2 undo of a sidebar cite: the card must not stay 'cited'", async () => {
    const sn = await snap();
    const u = pick(sn, (_u, l) => l.some((m) => m.st === "open" && m.s.source !== "engine"));
    await goTo(sn, u);
    const m = ctl.suggestions().find((m) => m.map.st === "open" && m.s.source !== "engine")!;
    assert.ok(m, "open card");
    const before = doc().getText();
    assert.ok(await ctl.citeCard(m.s.id, "end"), "cited from the card");
    assert.ok(doc().getText().includes(m.s.key), "key inserted");
    await waitFor(() => ctl.suggestions().find((y) => y.s.id === m.s.id)?.map.st === "cited", 10000, "card cited");
    await vscode.window.showTextDocument(doc(), { preserveFocus: false });
    await vscode.commands.executeCommand("undo");
    await waitFor(() => doc().getText() === before, 5000, "undo restored the text");
    await analysed();
    await waitFor(() => ctl.current?.anchor === u.norm && !ctl.current.unit.cites.includes(m.s.key), 10000,
      "re-segmented sentence without the cite");
    await sleep(1500);
    const st = ctl.suggestions().find((y) => y.s.id === m.s.id)?.map.st;
    const card = ctl.posted[ctl.posted.length - 1]?.view?.groups.flatMap((g) => [...g.main, ...g.engine])
      .find((c) => c.id === m.s.id);
    assert.strictEqual(st, "open", `after undo the text has no \\cite{${m.s.key}} but the card status is '${st}'` +
      ` (rendered card status: ${card?.status})`);
  });

  test("E1 code action 'Cite … at cursor' run after the document changed inserts at the (moved) cursor", async () => {
    const sn = await snap();
    const u = pick(sn, (_u, l) => l.some((m) => m.st === "open" && m.s.source !== "engine"));
    const words = Array.from(sn.text).slice(u.start, u.end).join("").split(" ");
    const cp = u.start + Array.from(words.slice(0, 3).join(" ")).length; // after the third word
    const p = posOf(sn, cp);
    ed.selection = new vscode.Selection(p, p);
    await sleep(100);
    const cas = (await vscode.commands.executeCommand<vscode.CodeAction[]>("vscode.executeCodeActionProvider",
      doc().uri, new vscode.Range(p, p))) ?? [];
    const ca = cas.find((c) => c.command?.command === "citeditor.citeAtCursor");
    assert.ok(ca, `cite-at-cursor action offered (${cas.map((c) => c.title).join(" | ")})`);
    const key = (ca.command!.arguments![0] as { keys: string[] }).keys[0];
    await editAbove("% autosave/formatter/other editor changed the file meanwhile\n");
    const want = doc().offsetAt(ed.selection.active); // the cursor moved with the text
    const before = doc().getText();
    const r = await vscode.commands.executeCommand<CiteResult>(ca.command!.command, ...(ca.command!.arguments ?? []));
    assert.ok(r?.applied, `applied (${r?.message})`);
    const t = doc().getText();
    assert.strictEqual(t.slice(0, want), before.slice(0, want), "nothing changed before the cursor");
    const at = t.indexOf(`\\cite{${key}}`, want);
    assert.ok(at >= want && at <= want + 1,
      `cite should be at the cursor (${want}), got ${at}: ${JSON.stringify(t.slice(at - 25, at + 30))}`);
  });

  test("S1 'cite at cursor' from the pool search when the key is already cited there does not throw", async () => {
    const h = (await vscode.commands.executeCommand<Hooks>("citeditor._bibSearchHooks"))!;
    await vscode.window.showTextDocument(doc(), { preserveFocus: false });
    ed = vscode.window.activeTextEditor!;
    const t0 = doc().getText();
    const m = /\\cite\{([A-Za-z][A-Za-z0-9_:-]+)\}/.exec(t0);
    assert.ok(m, "an existing \\cite{Key}");
    const p = doc().positionAt(m.index + "\\cite{".length + 1); // cursor inside the key
    ed.selection = new vscode.Selection(p, p);
    const prev = h.search;
    const done = vscode.commands.executeCommand("citeditor.searchPool", { query: m[1] });
    const s = await waitFor(() => h.search !== prev && h.search, 10000, "search session");
    let err: unknown;
    try {
      await s.act({ key: m[1] } as SearchResult, "cursor");
    } catch (e) {
      err = e;
    }
    await vscode.commands.executeCommand("workbench.action.closeQuickOpen");
    await done;
    assert.strictEqual(doc().getText(), t0, "text unchanged");
    assert.ok(!err, `act('cursor') threw: ${(err as Error)?.stack?.split("\n").slice(0, 2).join(" | ")}`);
  });

  test("M1 sidebar span highlight offsets in a sentence with a non-BMP character (code points vs UTF-16)", async () => {
    const sentence = "The \u{1D420} field 😀 of the flake is measured with a resistive thermometer in the laboratory.";
    const end = doc().lineAt(doc().lineCount - 1).range.end;
    const we = new vscode.WorkspaceEdit();
    we.insert(doc().uri, end, `\n\n${sentence}\n`);
    assert.ok(await vscode.workspace.applyEdit(we));
    const a = await analysed();
    const u = a.segment.units.find((u) => u.plain.includes("resistive thermometer in the laboratory"))!;
    assert.ok(u, "unit for the new sentence");
    const span = "resistive thermometer";
    const add = await x.api.addSuggestion({ name: FILE, anchor: u.norm, line: u.line, span, query: "review",
      result: { key: "ReviewSpanKey", title: "Review" } });
    vscode.commands.executeCommand("citeditor.refreshDocument");
    const sn = await waitFor(async () => {
      const s = await snap();
      const mm = s.seg.suggestions[String(add.id)];
      return mm && mm.so && s;
    }, 10000, "span mapped");
    await goTo(sn, u);
    const view = await waitFor(() => {
      const v = ctl.posted[ctl.posted.length - 1]?.view;
      return v && v.spans.length && v.plain === u.plain && v;
    }, 10000, "view with span");
    const [s0, s1] = view.spans[0];
    // the webview (media/sidebar/main.js highlightSpans) slices view.plain with these numbers as UTF-16 indices
    assert.strictEqual(view.plain.slice(s0, s1), span, `highlighted text is '${view.plain.slice(s0, s1)}'`);
  });

  test("S2 pool search 'cite at cursor' after an edit elsewhere (QuickPick open meanwhile) inserts at the moved cursor", async () => {
    const h = (await vscode.commands.executeCommand<Hooks>("citeditor._bibSearchHooks"))!;
    const sn = await snap();
    const u = pick(sn, () => true);
    await vscode.window.showTextDocument(doc(), { preserveFocus: false });
    ed = vscode.window.activeTextEditor!;
    const words = Array.from(sn.text).slice(u.start, u.end).join("").split(" ");
    const p = posOf(sn, u.start + Array.from(words.slice(0, 2).join(" ")).length);
    ed.selection = new vscode.Selection(p, p);
    const prev = h.search;
    const done = vscode.commands.executeCommand("citeditor.searchPool", { query: "S2 query" });
    const s = await waitFor(() => h.search !== prev && h.search, 10000, "search session");
    await editAbove("% edited while the search was open\n");
    const want = doc().offsetAt(ed.selection.active);
    const ok = await s.act({ key: "SearchMovedKey" } as SearchResult, "cursor");
    await vscode.commands.executeCommand("workbench.action.closeQuickOpen");
    await done;
    assert.ok(ok, "cited");
    const t = doc().getText();
    const at = t.indexOf("\\cite{SearchMovedKey}", want - 50);
    assert.ok(at >= want && at <= want + 1, `at ${at}, want ${want}: ${JSON.stringify(t.slice(at - 25, at + 30))}`);
  });

  test("B3 'cite after selection' when the selected words were replaced meanwhile: refused, nothing inserted", async () => {
    const sn = await snap();
    const u = pick(sn, (u) => /^[A-Za-z ,]+$/.test(Array.from(sn.text).slice(u.start, u.start + 40).join("")));
    await goTo(sn, u);
    const raw = Array.from(sn.text).slice(u.start, u.end).join("");
    const selText = raw.split(" ").slice(0, 3).join(" ");
    ed.selection = new vscode.Selection(posOf(sn, u.start), posOf(sn, u.start + Array.from(selText).length));
    await waitFor(() => ctl.sel?.anchor === u.norm && ctl.sel.status === "done", 30000, "selection box");
    // replace the end of the selection (the place the cite would go)
    const endPos = ed.selection.end;
    const we = new vscode.WorkspaceEdit();
    we.replace(doc().uri, new vscode.Range(endPos.translate(0, -2), endPos.translate(0, 1)), "XYZ");
    assert.ok(await vscode.workspace.applyEdit(we));
    const before = doc().getText();
    const ok = await ctl.selCite(["RefusedKey"]);
    assert.strictEqual(ok, false, "refused");
    assert.strictEqual(doc().getText(), before, "nothing inserted");
    await vscode.commands.executeCommand("undo");
  });

  test("probe 1: CRLF + tabs + umlauts/µ + emoji chapter: cite at end, after span and at cursor write the right text", async () => {
    const f = path.join(CHAPTERS, "review_crlf.tex");
    const lines = ["\\section{Prüfung}", "", "\tDie Schwerebeschleunigung 😀 wird mit µm-Genauigkeit gemessen.",
      "Ein Wärmesensor misst die Phase\tsehr genau", "", "Zweiter Absatz ohne Punkt"];
    fs.writeFileSync(f, lines.join("\r\n") + "\r\n");
    const d = await vscode.workspace.openTextDocument(f);
    const e2 = await vscode.window.showTextDocument(d);
    assert.strictEqual(d.eol, vscode.EndOfLine.CRLF);
    const a = await waitFor(() => { const a = x.state.getAnalysis(d.uri); return a && a.docVersion === d.version && a; },
      20000, "analysis");
    const i0 = a.segment.units.findIndex((u) => u.plain.startsWith("Die Schwere"));
    const r1 = await vscode.commands.executeCommand<CiteResult>("citeditor.citeAtEnd",
      { uri: d.uri.toString(), unitIndex: i0, anchor: a.segment.units[i0].norm, keys: ["KeyA"] });
    assert.ok(r1?.applied);
    const a2 = await waitFor(() => { const a = x.state.getAnalysis(d.uri); return a && a.docVersion === d.version && a; });
    const i1 = a2.segment.units.findIndex((u) => u.plain.startsWith("Ein Wärme"));
    const r2 = await vscode.commands.executeCommand<CiteResult>("citeditor.citeAfterSpan",
      { uri: d.uri.toString(), unitIndex: i1, anchor: a2.segment.units[i1].norm, keys: ["KeyB"], span: "misst die Phase" });
    assert.ok(r2?.applied, r2?.message);
    const p = d.positionAt(d.getText().indexOf("Zweiter Absatz") + "Zweiter".length);
    e2.selection = new vscode.Selection(p, p);
    const a3 = await waitFor(() => { const a = x.state.getAnalysis(d.uri); return a && a.docVersion === d.version && a; });
    const i2 = a3.segment.units.findIndex((u) => u.plain.startsWith("Zweiter"));
    const r3 = await vscode.commands.executeCommand<CiteResult>("citeditor.citeAtCursor",
      { uri: d.uri.toString(), unitIndex: i2, anchor: a3.segment.units[i2].norm, keys: ["KeyC"],
        cursor: a3.offsets.toCodePoint(d.offsetAt(p)) });
    assert.ok(r3?.applied, r3?.message);
    assert.strictEqual(d.getText(), ["\\section{Prüfung}", "",
      "\tDie Schwerebeschleunigung 😀 wird mit µm-Genauigkeit gemessen~\\cite{KeyA}.",
      "Ein Wärmesensor misst die Phase~\\cite{KeyB}\tsehr genau", "", "Zweiter~\\cite{KeyC} Absatz ohne Punkt", ""].join("\r\n"));
    await vscode.commands.executeCommand("workbench.action.files.revert");
    await vscode.commands.executeCommand("workbench.action.closeActiveEditor");
    ed = await vscode.window.showTextDocument(doc());
  });

  test("probe 2: two editors on the same file — sidebar 'cite at cursor' uses the active editor's cursor", async () => {
    const sn = await snap();
    const u = pick(sn, (_u, l) => l.some((m) => m.st === "open" && m.s.source !== "engine"));
    const left = await vscode.window.showTextDocument(doc(), vscode.ViewColumn.One);
    left.selection = new vscode.Selection(0, 0, 0, 0);
    const right = await vscode.window.showTextDocument(doc(), vscode.ViewColumn.Two);
    ed = right;
    const cp = u.start + Array.from(Array.from(sn.text).slice(u.start, u.end).join("").split(" ").slice(0, 2).join(" ")).length;
    const p = posOf(sn, cp);
    right.selection = new vscode.Selection(p, p);
    await waitFor(() => ctl.current?.anchor === u.norm, 10000, "current");
    const m = ctl.suggestions().find((m) => m.map.st === "open" && m.s.source !== "engine")!;
    const want = doc().offsetAt(p);
    assert.ok(await ctl.citeCard(m.s.id, "cursor"));
    const t = doc().getText();
    const at = t.indexOf(`\\cite{${m.s.key}}`, want - 50);
    assert.ok(at >= want && at <= want + 1, `at ${at} want ${want}: ${JSON.stringify(t.slice(at - 20, at + 20))}`);
    await vscode.commands.executeCommand("workbench.action.closeEditorsInGroup");
  });
});
