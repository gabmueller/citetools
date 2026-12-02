/**
 * Feature D integration tests: save hook (/api/bib/sync), paste BibTeX, pool search QuickPick, selection analysis,
 * addMissingBib. Everything runs on the fixture copy (temp chapters + temp references.bib).
 */
import * as assert from "assert";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import type { CiteditorExports } from "../../../src/extension";
import type { BibUi, hooks as HooksT, PasteItem } from "../../../src/features/bibSearch";
import { OffsetMap } from "../../../src/offsets";
import { activate, openChapter, sleep, waitFor, WORKSPACE } from "../helpers";

type Hooks = typeof HooksT;
const FILE = "02.tex";
// the synthetic thesis the fixture was copied from (citeditor/tests/fixtures/thesis): must stay untouched
const REAL_BIB = path.join(process.env.CITETOOLS_DIR || path.resolve(__dirname, "../../../../.."),
  "citeditor", "tests", "fixtures", "thesis", "references.bib");

suite("bibSearch (feature D)", () => {
  let x: CiteditorExports;
  let h: Hooks;
  let ed: vscode.TextEditor;
  let bibPath: string;
  let realBibBefore: string;
  const realUi = {} as BibUi;

  suiteSetup(async () => {
    ed = await openChapter(FILE);
    x = await activate();
    h = await vscode.commands.executeCommand<Hooks>("citeditor._bibSearchHooks");
    assert.ok(h && h.ui, "hooks reachable");
    Object.assign(realUi, h.ui);
    bibPath = x.config().bib;
    assert.ok(bibPath.startsWith(WORKSPACE), "bib is the fixture copy");
    realBibBefore = fs.readFileSync(REAL_BIB, "utf8");
  });

  teardown(() => {
    Object.assign(h.ui, realUi);
  });

  suiteTeardown(() => {
    // the source thesis was only read
    assert.strictEqual(fs.readFileSync(REAL_BIB, "utf8"), realBibBefore);
  });

  const docText = () => ed.document.getText();

  /** a sentence unit without cites (code-point offsets) and a cursor position inside it */
  async function sentence(skip = 0) {
    const text = docText();
    const seg = await x.api.segment(FILE, text);
    const us = seg.units.filter((u) => u.kind === "sentence" && !u.cites.length && u.words > 10 && /\.$/.test(u.plain));
    const u = us[skip];
    assert.ok(u, "a plain sentence");
    const offs = new OffsetMap(text);
    const pos = ed.document.positionAt(offs.toUtf16(u.start + 10));
    return { u, pos };
  }

  async function focusChapter(pos: vscode.Position) {
    ed = await vscode.window.showTextDocument(ed.document, { preview: false });
    ed.selection = new vscode.Selection(pos, pos);
  }

  async function appendAndSave(line: string) {
    const n = h.syncs.length;
    const end = ed.document.positionAt(docText().length);
    assert.ok(await ed.edit((e) => e.insert(end, line)));
    assert.ok(await ed.document.save(), "VS Code saved the document");
    await waitFor(() => h.syncs.length > n, 30000, "bib sync after save");
    await h.idle();
    return h.syncs[h.syncs.length - 1];
  }

  test("save hook: a new resolvable key is appended to the temp bib, the .tex is only written by VS Code", async () => {
    const d = await x.api.data(FILE);
    const cand = d.suggestions.find((s) => !s.in_bib && !s.placeholder && /^[A-Za-z]+\d{4}[a-z]?$/.test(s.key)
      && !d.bib_keys.includes(s.key));
    assert.ok(cand, "a suggested key that is not in the bib yet");
    const key = cand.key;
    const bibBefore = fs.readFileSync(bibPath, "utf8");
    assert.ok(!new RegExp(`@\\w+\\{${key},`).test(bibBefore));
    const texPath = path.join(x.config().texRoot, FILE);
    const backups = path.join(path.dirname(x.config().db), "backups");
    const nBackups = () => fs.existsSync(backups) ? fs.readdirSync(backups).filter((f) => f.endsWith(".tex")).length : 0;
    const b0 = nBackups();
    const noticesBefore = h.notices.length;

    const rec = await appendAndSave(`\nA test sentence for the save hook~\\cite{${key}}.\n`);
    assert.strictEqual(rec.file, FILE);
    assert.ok(!rec.error, rec.error);
    const added = rec.result!.bib.added.map((a) => a.key);
    assert.deepStrictEqual(added, [key], JSON.stringify(rec.result!.bib));
    const bibAfter = fs.readFileSync(bibPath, "utf8");
    assert.ok(bibAfter.startsWith(bibBefore.trimEnd()), "appended only");
    assert.ok(new RegExp(`@\\w+\\{${key},`).test(bibAfter), "entry in the temp bib");
    // the .tex on disk is exactly what VS Code saved, the server wrote no backup/tmp files of it
    assert.strictEqual(fs.readFileSync(texPath, "utf8"), docText());
    assert.strictEqual(nBackups(), b0, "no .tex backup by the server");
    assert.ok(!fs.readdirSync(path.dirname(texPath)).some((f) => f.endsWith(".citeditor.tmp")));
    assert.strictEqual(rec.result!.on_disk, true);
    // notified (entries were added), and the bib keys now include it
    assert.match(rec.notified ?? "", new RegExp(`added to references.bib: ${key}`));
    assert.ok(h.notices.slice(noticesBefore).some((n) => n.message.includes(key)));
    assert.ok((await x.api.data(FILE)).bib_keys.includes(key));
  });

  test("save hook is quiet: a missing key is reported once, not on every save", async () => {
    const r1 = await appendAndSave("\nUnknown~\\cite{NoSuchKeyZz1900}.\n");
    assert.deepStrictEqual(r1.result!.bib.missing, ["NoSuchKeyZz1900"]);
    assert.match(r1.notified ?? "", /NO bib entry found for: NoSuchKeyZz1900/);
    const r2 = await appendAndSave("% another edit\n");
    assert.deepStrictEqual(r2.result!.bib.missing, ["NoSuchKeyZz1900"]);
    assert.strictEqual(r2.notified, undefined, "same problem again: no notification");
    const r3 = await appendAndSave("% plain edit\n");
    assert.strictEqual(r3.notified, undefined);
    // a main.tex (not a chapter of texRoot) save does not sync
    const n = h.syncs.length;
    const main = await vscode.workspace.openTextDocument(path.join(WORKSPACE, "main.tex"));
    const med = await vscode.window.showTextDocument(main);
    await med.edit((e) => e.insert(new vscode.Position(0, 0), "% x\n"));
    await main.save();
    await sleep(1500);
    assert.strictEqual(h.syncs.length, n, "no sync for non-chapter files");
    await vscode.commands.executeCommand("workbench.action.closeActiveEditor");
  });

  test("addMissingBib reports the current buffer's missing keys", async () => {
    await focusChapter(new vscode.Position(0, 0));
    const r = await vscode.commands.executeCommand<{ bib: { missing: string[] } }>("citeditor.addMissingBib");
    assert.ok(r, "result");
    assert.deepStrictEqual(r.bib.missing, ["NoSuchKeyZz1900"]);
    assert.match(h.notices[h.notices.length - 1].message, /NoSuchKeyZz1900/);
  });

  test("pasteBibtex: preview -> edited key -> appended -> cited at the end of the sentence (with a duplicate)", async () => {
    // a duplicate: an existing bib entry with a DOI under another key
    const bib = fs.readFileSync(bibPath, "utf8");
    const m = /@article\{([^,\s]+),[^@]*?\bdoi\s*=\s*[{"]10\.[^@]*?\n\}/i.exec(bib);
    assert.ok(m, "an entry with a doi");
    const dupKey = m[1];
    const dupText = m[0].replace(`{${dupKey},`, "{someOtherKey2000,");
    const novel = `@article{zz1,\n  title = {An entirely made-up paper on citeditor test fixtures},\n` +
      `  author = {Zzyzxtest, Quentin and Other, Ann},\n  journal = {Journal of Tests},\n  year = {2031}\n}`;
    const { u, pos } = await sentence(0);
    await focusChapter(pos);
    let previewed: PasteItem[] = [];
    let editAsked: PasteItem | undefined;
    let citeModeArgs: [string[], boolean] | undefined;
    h.ui.pickEntries = async (items) => { previewed = items; return items; };
    h.ui.editKey = async (it) => { editAsked = it; return "ZzyzxtestEdited2031"; };
    h.ui.pickCiteMode = async (keys, canCite) => { citeModeArgs = [keys, canCite]; return "end"; };
    const before = docText();
    const r = await vscode.commands.executeCommand<{ added: string[]; cited: string; citedKeys: string[] }>(
      "citeditor.pasteBibtex", { text: novel + "\n\n" + dupText });
    assert.strictEqual(previewed.length, 2);
    const nv = previewed.find((p) => !p.duplicate_of)!;
    assert.strictEqual(nv.key, "Zzyzxtest2031", "proposed FirstAuthorYear key");
    assert.strictEqual(previewed.find((p) => p.duplicate_of)!.duplicate_of, dupKey);
    assert.strictEqual(editAsked?.key, "Zzyzxtest2031", "key edit offered only for the new entry");
    assert.deepStrictEqual(r.added, ["ZzyzxtestEdited2031"]);
    assert.deepStrictEqual(citeModeArgs, [["ZzyzxtestEdited2031", dupKey], true]);
    const after = fs.readFileSync(bibPath, "utf8");
    assert.match(after, /@article\{ZzyzxtestEdited2031,/);
    assert.match(after, /% added by citeditor \(pasted\)/);
    assert.strictEqual(r.cited, "end");
    const txt = docText();
    assert.notStrictEqual(txt, before);
    const cite = `\\cite{ZzyzxtestEdited2031,${dupKey}}`;
    assert.ok(txt.includes(cite), "cite inserted");
    // inserted in that sentence, before its final period
    const seg = await x.api.segment(FILE, txt);
    const nu = seg.units.find((v) => v.cites.includes("ZzyzxtestEdited2031"))!;
    assert.ok(nu && nu.plain.startsWith(u.plain.slice(0, 30)), "the targeted sentence got the cite");
    assert.ok(ed.document.isDirty, "VS Code holds the edit (the server wrote nothing)");
    assert.strictEqual(fs.readFileSync(path.join(x.config().texRoot, FILE), "utf8").includes(cite), false);
    await ed.document.save();
    await h.idle();
  });

  test("pasteBibtex takes BibTeX selected in an editor; already-present keys are refused", async () => {
    const doc = await vscode.workspace.openTextDocument({ language: "plaintext", content:
      "@article{q,\n  title = {An entirely made-up paper on citeditor test fixtures},\n" +
      "  author = {Zzyzxtest, Quentin},\n  year = {2031}\n}\n" });
    const ued = await vscode.window.showTextDocument(doc);
    ued.selection = new vscode.Selection(new vscode.Position(0, 0), doc.positionAt(doc.getText().length));
    let canCiteSeen: boolean | undefined;
    h.ui.pasteText = async () => { throw new Error("must not ask: the selection is the input"); };
    h.ui.pickEntries = async (items) => items;
    h.ui.editKey = async () => "ZzyzxtestEdited2031";             // taken by the previous test
    h.ui.pickCiteMode = async (_k, canCite) => { canCiteSeen = canCite; return "none"; };
    const r = await vscode.commands.executeCommand<{ added: string[]; refused: { key: string; reason: string }[];
      items: PasteItem[] }>("citeditor.pasteBibtex");
    assert.strictEqual(r.items.length, 1);
    // same title as the entry added before -> recognised as a duplicate: nothing added, its key offered for citing
    assert.strictEqual(r.items[0].duplicate_of, "ZzyzxtestEdited2031");
    assert.deepStrictEqual(r.added, []);
    assert.strictEqual(canCiteSeen, false, "no chapter editor active: no cite option");
    // a different paper whose edited key is already taken -> refused by the server, nothing written
    const bibBefore = fs.readFileSync(bibPath, "utf8");
    let citeAsked = false;
    h.ui.pickCiteMode = async () => { citeAsked = true; return "none"; };
    const r2 = await vscode.commands.executeCommand<{ added: string[]; refused: { key: string; reason: string }[] }>(
      "citeditor.pasteBibtex", { text: "@book{b,\n  title = {Another invented book for citeditor tests},\n" +
        "  author = {Qwertytest, Bea},\n  year = {2030}\n}\n" });
    assert.deepStrictEqual(r2.added, []);
    assert.deepStrictEqual(r2.refused, [{ key: "ZzyzxtestEdited2031", reason: "already in the bib" }]);
    assert.strictEqual(citeAsked, false);
    assert.strictEqual(fs.readFileSync(bibPath, "utf8"), bibBefore);
    assert.match(h.notices[h.notices.length - 1].message, /not added: ZzyzxtestEdited2031 \(already in the bib\)/);
    await vscode.window.showTextDocument(doc);
    await vscode.commands.executeCommand("workbench.action.revertAndCloseActiveEditor");
  });

  test("default paste input: a scratch bibtex editor (clipboard prefilled); closing it cancels", async () => {
    let clipOk = true;
    try {
      await vscode.env.clipboard.writeText("@misc{c1,\n  title = {Clipboard entry},\n  year = {2020}\n}");
    } catch {
      clipOk = false;
    }
    const p = h.defaultUi.pasteText();
    const scratch = await waitFor(() => {
      const d = vscode.window.activeTextEditor?.document;
      return d && d.isUntitled && /Paste one or more BibTeX entries/.test(d.getText()) ? d : undefined;
    }, 10000, "scratch editor");
    assert.strictEqual(scratch.languageId === "bibtex" || scratch.languageId === "plaintext", true);
    const clipText = await Promise.resolve(vscode.env.clipboard.readText()).catch(() => "");
    if (clipOk && clipText.includes("Clipboard entry")) assert.match(scratch.getText(), /Clipboard entry/);
    await vscode.commands.executeCommand("workbench.action.revertAndCloseActiveEditor");
    assert.strictEqual(await Promise.race([p, sleep(5000).then(() => "timeout")]), undefined, "closed = cancelled");
  });

  test("searchPool: live QuickPick results for a key and for an author; accept cites at the cursor", async () => {
    const d = await x.api.data(FILE);
    // a pool paper with a co-author: the co-author's surname finds it by author (the first author's name is also
    // the key's prefix and would match as key)
    const cands = d.suggestions.filter((v) => v.in_pool && !v.placeholder && v.authors && /^[A-Z][a-z]+[A-Za-z]*\d{4}$/.test(v.key));
    const info = (await x.api.post<{ keys: Record<string, { authors: string[] }> }>("/api/bib/keys",
      { keys: [...new Set(cands.map((v) => v.key))] })).keys;
    const s = cands.find((v) => (info[v.key]?.authors ?? []).length >= 2)!;
    assert.ok(s, "a pool suggestion with two or more authors");
    const { pos } = await sentence(1);
    await focusChapter(pos);
    const done = vscode.commands.executeCommand<{ action: string; key: string; value: boolean }>(
      "citeditor.searchPool", { query: s.key });
    const ss = await waitFor(() => h.search && h.search.results.length ? h.search : undefined, 30000, "key results");
    assert.strictEqual(ss.results[0].key, s.key, "the key is the first hit");
    assert.strictEqual(ss.results[0].match, "key");
    assert.strictEqual(ss.pick.items[0].label, s.key);
    // typing: an author surname (live via onDidChangeValue)
    const coauthors = info[s.key].authors;
    const surname = authorSurname(JSON.stringify([coauthors[coauthors.length - 1]]));
    ss.pick.value = surname;
    const authorHit = await waitFor(() => ss.results.find((r) => r.match === "author"), 20000,
      `author results for ${surname}`);
    assert.ok(authorHit);
    assert.ok(ss.results.every((r) => typeof r.in_bib === "boolean"));
    // back to the key and accept the first item via the real QuickPick
    ss.pick.value = s.key;
    await waitFor(() => ss.results[0]?.key === s.key && ss.pick.items[0]?.label === s.key && !ss.pick.busy, 20000, "key again");
    let actionAsked: string | undefined;
    h.ui.pickAction = async (r, canCite) => { actionAsked = `${r.key}|${canCite}`; return "cursor"; };
    const before = docText();
    await sleep(300);
    await vscode.commands.executeCommand("workbench.action.acceptSelectedQuickOpenItem");
    const res = await Promise.race([done, sleep(20000).then(() => undefined)]);
    assert.ok(res, "QuickPick accepted");
    assert.strictEqual(actionAsked, `${s.key}|true`);
    assert.deepStrictEqual([res.action, res.key, res.value], ["cursor", s.key, true]);
    const txt = docText();
    const off = ed.document.offsetAt(pos);
    assert.strictEqual(txt.slice(0, off), before.slice(0, off), "text before the cursor unchanged");
    assert.ok(txt.slice(off).startsWith(`~\\cite{${s.key}}`) || txt.slice(off - 1).includes(`\\cite{${s.key}}`),
      `cite at the cursor: ${JSON.stringify(txt.slice(off - 20, off + 40))}`);
  });

  test("search result 'add as suggestion' attaches a manual card to the sentence at the cursor", async () => {
    const { u, pos } = await sentence(2);
    await focusChapter(pos);
    const done = vscode.commands.executeCommand("citeditor.searchPool", { query: "suspended graphene" });
    const ss = await waitFor(() => h.search && h.search.results.length ? h.search : undefined, 30000, "text results");
    const r = ss.results[0];
    const x1 = await ss.act(r, "suggest") as { ok: boolean; id: number };
    assert.ok(x1.ok && x1.id);
    await vscode.commands.executeCommand("workbench.action.closeQuickOpen");
    assert.strictEqual(await Promise.race([done, sleep(5000).then(() => "timeout")]), undefined, "closed = no action");
    const d = await x.api.data(FILE);
    const card = d.suggestions.find((v) => v.id === x1.id)!;
    assert.strictEqual(card.key, r.key);
    assert.strictEqual(card.source, "manual");
    assert.strictEqual(card.anchor, u.norm);
  });

  test("analyseSelection: references for the selected words in the QuickPick", async () => {
    // a plain sentence whose first words the pool knows (earlier tests cited into the first ones)
    let u: Awaited<ReturnType<typeof sentence>>["u"] | undefined;
    let words = "";
    for (let k = 0; k < 8 && !u; k++) {
      const c = await sentence(k).then((r) => r.u, () => undefined);
      if (!c) break;
      const w = c.plain.split(/\s+/).slice(0, 5).join(" ");
      if ((await x.api.liveSelection(w, c.plain, 8)).results.length) [u, words] = [c, w];
    }
    assert.ok(u, "a sentence with pool hits for its first words");
    const text = docText();
    const offs = new OffsetMap(text);
    const a = text.indexOf(words, offs.toUtf16(u!.start));
    assert.ok(a >= 0, "words found in the raw text");
    ed = await vscode.window.showTextDocument(ed.document);
    ed.selection = new vscode.Selection(ed.document.positionAt(a), ed.document.positionAt(a + words.length));
    h.search = undefined;
    const done = vscode.commands.executeCommand("citeditor.analyseSelection");
    const ss = await waitFor(() => h.search, 60000, "selection QuickPick");
    assert.ok(ss.results.length > 0, "results for the selection");
    assert.ok(ss.pick.items.length === ss.results.length);
    await vscode.commands.executeCommand("workbench.action.closeQuickOpen");
    assert.strictEqual(await Promise.race([done, sleep(5000).then(() => "timeout")]), undefined);
  });
});

function authorSurname(authors: string): string {
  let first = authors;
  try {
    const a = JSON.parse(authors);
    if (Array.isArray(a)) first = String(a[0]);
  } catch {
    first = authors.split(/,| and /)[0];
  }
  first = first.trim();
  // "Surname, Given" or "Given Surname"
  return first.includes(",") ? first.split(",")[0].trim() : first.split(/\s+/).pop()!;
}
