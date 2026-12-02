/**
 * Feature C: diagnostics for cited keys no thesis bib has, hover on \cite keys, quick fixes (Did you mean / Add bib
 * entry / Resolve to), updates on edits and on bib file changes. Runs against the fixture copy of the thesis; the
 * test text is appended to the open 02.tex buffer (never saved) and the fixture references.bib is edited on disk.
 */
import * as assert from "assert";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import type { CiteditorExports } from "../../../src/extension";
import { activate, openChapter, sleep, waitFor, WORKSPACE } from "../helpers";

const SRC = "citeditor";
type Info = { key: string; in_bib: boolean; in_pool?: boolean; addable?: boolean; title?: string; has_pdf?: boolean;
  close?: { in_bib: boolean }[]; same_as?: string | null };

suite("hoverDiagnostics", () => {
  let x: CiteditorExports;
  let ed: vscode.TextEditor;
  let poolKey = "";
  const bibPath = () => path.join(WORKSPACE, "references.bib");

  const diags = () => vscode.languages.getDiagnostics(ed.document.uri).filter((d) => d.source === SRC);
  const diagFor = (key: string) => diags().find((d) => ed.document.getText(d.range) === key);
  /** after an edit the old diagnostics keep their old ranges until the debounced refresh: wait for the key */
  const needDiag = (key: string) => waitFor(() => diagFor(key), 10000, `diagnostic for ${key}`);
  /** position inside the n-th occurrence of `needle` (after `after`) */
  const posOf = (needle: string, after = 0) => {
    const t = ed.document.getText();
    const i = t.indexOf(needle, after);
    assert.ok(i >= 0, `${needle} not in the document`);
    return ed.document.positionAt(i + 2);
  };
  const hoverText = async (pos: vscode.Position) => {
    const hs = await vscode.commands.executeCommand<vscode.Hover[]>("vscode.executeHoverProvider", ed.document.uri, pos);
    return hs.flatMap((h) => h.contents.map((c) => (typeof c === "string" ? c : (c as vscode.MarkdownString).value))).join("\n");
  };
  /** our quick fixes (the returned actions carry no diagnostics; other providers, e.g. copilot, add their own kinds) */
  const OURS = /^(Did you mean |Add bib entry for |Resolve to )/;
  const actions = async (range: vscode.Range) =>
    (await vscode.commands.executeCommand<vscode.CodeAction[]>("vscode.executeCodeActionProvider", ed.document.uri, range,
      vscode.CodeActionKind.QuickFix.value)).filter((a) => a.kind?.value === "quickfix" && OURS.test(a.title));
  let base = 0; // offset where the test text starts

  suiteSetup(async function () {
    // the synthetic bib does not have the pool paper DeValmont2024 yet: add it (an own key name of it is tested below)
    const bib0 = fs.readFileSync(bibPath(), "utf8");
    if (!/@\w+\{DeValmont2024,/.test(bib0))
      fs.writeFileSync(bibPath(), bib0.trimEnd() + "\n\n@article{DeValmont2024,\n  author = {d'Aubrac de Valmont, Lena},\n"
        + "  title = {Phonon transport at arbitrary orientations and strain rates},\n  year = {2024},\n"
        + "  doi = {10.0000/synth.2024.1}\n}\n");
    ed = await openChapter("02.tex");
    x = await activate();
    // a pool paper that is not in the bib and for which an entry can be generated offline
    const d = await x.api.data("02.tex");
    const cands = [...new Set(d.suggestions.filter((s) => !s.in_bib && !s.placeholder && /^[A-Za-z]+\d{4}$/.test(s.key))
      .map((s) => s.key))].slice(0, 40);
    const r = await x.api.post<{ keys: Record<string, Info> }>("/api/bib/keys", { keys: cands });
    poolKey = Object.values(r.keys).find((i) => i.in_pool && i.addable && !i.in_bib && i.title &&
      !i.same_as && !(i.close ?? []).some((c) => c.in_bib))?.key ?? "";
    assert.ok(poolKey, "a pool key that is not in the bib");
    const bib = fs.readFileSync(bibPath(), "utf8");
    assert.ok(/@\w+\{Hansdottir2022,/.test(bib) && /@\w+\{DeValmont2024,/.test(bib), "fixture bib has Hansdottir2022, DeValmont2024");
  });

  test("diagnostics: typo key, unknown key, pool key, own key name — not the valid or commented ones", async () => {
    base = ed.document.getText().length;
    const add = "\n\nTypo test~\\cite{Hansdotir2022,Zzyzxq1900,Hansdottir2022}. Pool test~\\cite{" + poolKey + "}." +
      " Own name~\\cite{Valmont2024}. Moved~\\cite{DeValmont2024}.\n% commented \\cite{CommentedOut1999}\n";
    await ed.edit((e) => e.insert(ed.document.positionAt(base), add));
    const want = ["Hansdotir2022", "Zzyzxq1900", poolKey, "Valmont2024"];
    await waitFor(() => want.every((k) => diagFor(k)), 20000, "diagnostics for the inserted keys");
    for (const k of ["Hansdottir2022", "DeValmont2024", "CommentedOut1999"]) assert.strictEqual(diagFor(k), undefined, k);
    const d = await needDiag("Hansdotir2022");
    assert.strictEqual(d.severity, vscode.DiagnosticSeverity.Warning);
    assert.strictEqual(ed.document.offsetAt(d.range.start), ed.document.getText().indexOf("Hansdotir2022", base));
    assert.match(d.message, /"Hansdotir2022" is not in any thesis bib file; did you mean Hansdottir2022\?/);
    assert.match(diagFor("Zzyzxq1900")!.message, /unknown to the reference pool/);
    assert.match(diagFor("Valmont2024")!.message, /in the bib as DeValmont2024/);
    assert.match(diagFor(poolKey)!.message, /reference pool; an entry can be added/);
    // only keys in the test text carry diagnostics among what we inserted
    assert.ok(diags().filter((g) => ed.document.offsetAt(g.range.start) >= base).length === 4);
  });

  test("hover on a key in the bib: title, authors, year, venue, in-bib status, links", async () => {
    const h = await hoverText(posOf("Hansdottir2022}", base));
    assert.match(h, /\*\*Hansdottir2022\*\*/);
    assert.match(h, /2022/);
    assert.match(h, /in references\.bib/);
    assert.match(h, /\[BibTeX\]\(command:citeditor\.showBibEntry\?/);
    const info = x.api.post<{ keys: Record<string, { title: string; doi: string | null; has_pdf: boolean }> }>(
      "/api/bib/keys", { keys: ["Hansdottir2022"] });
    const w = (await info).keys.Hansdottir2022;
    assert.ok(h.includes(w.title.replace(/[{}]/g, "").split(" ")[0]), "title in the hover");
    if (w.doi) assert.ok(h.includes(`https://doi.org/${w.doi}`), "DOI link");
    // PDF link -> citeditor.openPdf (built-in viewer at the quote's page), args [key, page, quote]
    if (w.has_pdf) assert.match(h, /\(command:citeditor\.openPdf\?%5B%22Hansdottir2022%22/, "PDF link");
    // not on a key: no hover from us
    const none = await hoverText(ed.document.positionAt(base + 3));
    assert.ok(!/\*\*Hansdottir2022\*\*/.test(none));
  });

  test("hover on keys not in the bib", async () => {
    assert.match(await hoverText(posOf("Hansdotir2022", base)), /not in any thesis bib file \(unknown key\)/);
    const p = await hoverText(posOf(poolKey + "}", base));
    assert.match(p, /not in any thesis bib file \(in the reference pool\)/);
    assert.match(p, new RegExp(`\\*\\*${poolKey}\\*\\* — `), "pool paper title");
  });

  test("hover shows the reviewed quote + page of this sentence", async function () {
    // find a cited suggestion with a quote in 02.tex (the import maps review results to sentences)
    const text = ed.document.getText();
    const seg = await x.api.segment("02.tex", text);
    const d = await x.api.data("02.tex");
    const s = d.suggestions.find((s) => s.quote && s.quote.length > 20 && seg.suggestions[String(s.id)]?.u != null &&
      seg.units[seg.suggestions[String(s.id)].u!].cites.includes(s.key));
    if (!s) this.skip();
    const u = seg.units[seg.suggestions[String(s!.id)].u!];
    const at = text.indexOf(s!.key, u.start); // BMP-only chapter: code points = UTF-16
    assert.ok(at >= 0 && at < u.end + 40);
    const h = await hoverText(ed.document.positionAt(at + 1));
    const words = s!.quote!.replace(/\s+/g, " ").trim().split(" ").slice(0, 4).join(" ").replace(/[{}]/g, "");
    assert.ok(h.includes("> “"), h);
    assert.ok(h.replace(/\\/g, "").includes(words), `quote "${words}" in hover:\n${h}`);
    if (s!.page) assert.ok(h.includes(`(p. ${s!.page})`));
  });

  test("quick fix: Did you mean Hansdottir2022? replaces the typo key and clears the diagnostic", async () => {
    const d = await needDiag("Hansdotir2022");
    const acts = await actions(d.range);
    const titles = acts.map((a) => a.title);
    assert.deepStrictEqual(titles, ["Did you mean Hansdottir2022?"]);
    assert.ok(acts[0].isPreferred);
    assert.ok(await vscode.workspace.applyEdit(acts[0].edit!));
    assert.ok(ed.document.getText().includes("\\cite{Hansdottir2022,Zzyzxq1900,Hansdottir2022}"));
    await waitFor(() => !diagFor("Hansdotir2022") && diagFor("Zzyzxq1900"), 10000, "typo diagnostic gone, others stay");
  });

  test("unknown key gets no quick fix", async () => {
    assert.deepStrictEqual((await actions((await needDiag("Zzyzxq1900")).range)).map((a) => a.title), []);
  });

  test("quick fix for an own key name of a paper in the bib: use the bib key", async () => {
    const acts = await actions((await needDiag("Valmont2024")).range);
    assert.strictEqual(acts[0]?.title, "Did you mean DeValmont2024? (same paper, in the bib)");
    assert.ok(await vscode.workspace.applyEdit(acts[0].edit!));
    assert.ok(ed.document.getText().includes("Own name~\\cite{DeValmont2024}."));
    await waitFor(() => !diagFor("Valmont2024"), 10000, "own-key diagnostic gone");
  });

  test("quick fix: Add bib entry for a pool key writes the fixture bib and clears the diagnostic", async () => {
    const before = fs.readFileSync(bibPath(), "utf8");
    const acts = await actions((await needDiag(poolKey)).range);
    const add = acts.find((a) => a.title === `Add bib entry for ${poolKey}`);
    assert.ok(add?.command, acts.map((a) => a.title).join(" | "));
    const r = await vscode.commands.executeCommand<{ added: string[]; error?: string }>(add!.command!.command,
      ...(add!.command!.arguments ?? []));
    assert.deepStrictEqual(r.added, [poolKey], r.error);
    const after = fs.readFileSync(bibPath(), "utf8");
    assert.ok(after.startsWith(before.trimEnd()) && new RegExp(`@\\w+\\{${poolKey},`).test(after), "entry appended");
    await waitFor(() => !diagFor(poolKey), 10000, "pool-key diagnostic gone");
    assert.match(await hoverText(posOf(poolKey + "}", base)), /in references\.bib/);
    // the editor text is unchanged by the bib action (the server never writes the .tex)
    assert.ok(ed.document.isDirty);
  });

  test("bib file change on disk updates diagnostics; Resolve to <pool key> fix", async () => {
    // drop DeValmont2024 from the fixture bib: its cites become unknown and Valmont-style names resolve to the pool
    const bib = fs.readFileSync(bibPath(), "utf8");
    const m = /@\w+\{DeValmont2024,[\s\S]*?\n\}\s*\n/.exec(bib)!;
    fs.writeFileSync(bibPath(), bib.slice(0, m.index) + bib.slice(m.index + m[0].length));
    await waitFor(() => diagFor("DeValmont2024"), 15000, "diagnostic after the bib entry was removed");
    // a made-up name for that paper now resolves to the pool key (not in the bib any more)
    const at = ed.document.getText().length;
    await ed.edit((e) => e.insert(ed.document.positionAt(at), "Orientations~\\cite{dAubrac2024}.\n"));
    const d = await waitFor(() => diagFor("dAubrac2024"), 10000, "dAubrac2024 diagnostic");
    const acts = await actions(d.range);
    const res = acts.find((a) => a.title.startsWith("Resolve to DeValmont2024"));
    assert.ok(res, acts.map((a) => a.title).join(" | "));
    assert.ok(acts.some((a) => a.title === "Add bib entry for dAubrac2024"), "addable via the matched pool paper");
    assert.ok(await vscode.workspace.applyEdit(res!.edit!));
    assert.ok(ed.document.getText().includes("Orientations~\\cite{DeValmont2024}."));
    // restore the entry: the diagnostics go away again
    fs.writeFileSync(bibPath(), bib);
    await waitFor(() => !diagFor("DeValmont2024"), 15000, "diagnostic gone after the bib entry came back");
  });

  test("debounced update on typing; refreshDiagnostics command", async () => {
    const at = ed.document.getText().length;
    await ed.edit((e) => e.insert(ed.document.positionAt(at), "Typing~\\cite{Qqqq"));
    await ed.edit((e) => e.insert(ed.document.positionAt(at + "Typing~\\cite{Qqqq".length), "x1999}.\n"));
    await waitFor(() => diagFor("Qqqqx1999"), 10000, "diagnostic for the typed key");
    await sleep(600);
    assert.strictEqual(diagFor("Qqqq"), undefined, "no stale diagnostic from the half-typed key");
    const n = await vscode.commands.executeCommand<number>("citeditor.refreshDiagnostics");
    assert.ok(typeof n === "number" && n >= 2);
    assert.ok(diagFor("Qqqqx1999") && diagFor("Zzyzxq1900"));
  });

  test("showBibEntry opens the BibTeX of a key (argument or key under the cursor)", async () => {
    const doc = await vscode.commands.executeCommand<vscode.TextDocument>("citeditor.showBibEntry", "Hansdottir2022");
    assert.ok(doc && /@\w+\{Hansdottir2022,/.test(doc.getText()) && /in the thesis bib/.test(doc.getText()));
    await vscode.window.showTextDocument(ed.document);
    const p = posOf("Hansdottir2022,Zzyzxq1900", base);
    ed = vscode.window.activeTextEditor!;
    ed.selection = new vscode.Selection(p, p);
    const doc2 = await vscode.commands.executeCommand<vscode.TextDocument>("citeditor.showBibEntry");
    assert.ok(doc2 && /@\w+\{Hansdottir2022,/.test(doc2.getText()));
  });
});
