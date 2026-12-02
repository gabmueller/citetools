/**
 * Feature B integration: the suggestions webview view inside VS Code, against the citeditor server on the fixture copy.
 *
 * The real webview (media/sidebar/main.js) runs in the workbench and reports every render back ({type:"rendered"}),
 * so the tests check what it actually drew. User actions are fed through SidebarController.handle(), the same
 * entry point the webview's postMessage reaches (clicks themselves are covered by the Playwright test in
 * test/webview/). Test sentences are chosen from the live segmentation of 02.tex by criteria, not hard-coded.
 */
import * as assert from "assert";
import * as vscode from "vscode";
import type { Edit, SegmentResponse, Suggestion, Unit } from "../../../src/api";
import type { CiteditorExports } from "../../../src/extension";
import type { SidebarController } from "../../../src/features/sidebar";
import { selPlain } from "../../../src/features/sidebarModel";
import { OffsetMap } from "../../../src/offsets";
import type { CurrentSentence } from "../../../src/state";
import { activate, alive, openChapter, recordPid, sleep, waitFor } from "../helpers";

const FILE = "02.tex";

interface Snap {
  text: string;
  off: OffsetMap;
  seg: SegmentResponse;
  sugg: Suggestion[];
  /** unit index -> mapped suggestions */
  by: Map<number, { s: Suggestion; st: string; so: boolean; sr?: [number, number] }[]>;
}

suite("sidebar (feature B)", function () {
  this.timeout(120000);
  let x: CiteditorExports;
  let ctl: SidebarController;
  let ed: vscode.TextEditor;
  const used = new Set<string>(); // anchors already edited by a test
  let aPublished = 0, fallbackPublished = 0;

  const doc = () => ed.document;

  async function snap(): Promise<Snap> {
    const text = doc().getText();
    const seg = await x.api.segment(FILE, text);
    const data = await x.api.data(FILE);
    const by: Snap["by"] = new Map();
    for (const s of data.suggestions) {
      const m = seg.suggestions[String(s.id)];
      if (!m || m.u === null) continue;
      if (!by.has(m.u)) by.set(m.u, []);
      by.get(m.u)!.push({ s, st: m.st, so: !!m.so, sr: m.sr });
    }
    return { text, off: new OffsetMap(text), seg, sugg: data.suggestions, by };
  }

  /** first unused plain sentence without cites matching `pred` */
  function pick(sn: Snap, pred: (u: Unit, l: NonNullable<ReturnType<Snap["by"]["get"]>>) => boolean): Unit {
    const u = sn.seg.units.find((u) => u.kind === "sentence" && !u.cites.length && !used.has(u.norm) && u.words >= 6
      && pred(u, sn.by.get(u.idx) ?? []));
    assert.ok(u, "no suitable sentence in the fixture");
    used.add(u.norm);
    return u;
  }

  const posOf = (sn: Snap, cp: number) => doc().positionAt(sn.off.toUtf16(cp));

  /** Put the cursor into unit `u` and wait for the current sentence (published by feature A). */
  async function goTo(sn: Snap, u: Unit, cp = u.start + 1): Promise<CurrentSentence> {
    await vscode.window.showTextDocument(doc(), { preserveFocus: false });
    ed = vscode.window.activeTextEditor!;
    const p = posOf(sn, cp);
    ed.selection = new vscode.Selection(p, p);
    try {
      await waitFor(() => ctl.current?.anchor === u.norm, 8000, "feature A to publish the current sentence");
      aPublished++;
    } catch {
      // feature A not available: publish exactly what A would (unit at the cursor + its mapped suggestions)
      fallbackPublished++;
      const l = (sn.by.get(u.idx) ?? []).map(({ s }) => ({ s, map: sn.seg.suggestions[String(s.id)] }));
      x.state.setCurrent({ uri: doc().uri, file: FILE, unitIndex: u.idx, anchor: u.norm,
        range: new vscode.Range(posOf(sn, u.start), posOf(sn, u.end)), plain: u.plain, unit: u, suggestions: l });
    }
    await waitFor(() => ctl.current?.anchor === u.norm, 5000, "controller current");
    return ctl.current!;
  }

  /** the webview's own report of what it rendered matches the model's card order */
  async function rendered(what = "webview render"): Promise<number[]> {
    const r = await waitFor(() => {
      const r = ctl.rendered;
      const want = ctl.order();
      return r && !r.empty && r.focused === ctl.focused && JSON.stringify(r.cards) === JSON.stringify(want) && r;
    }, 10000, what);
    return r.cards;
  }

  function lastView() {
    const m = ctl.posted[ctl.posted.length - 1];
    assert.ok(m && m.view, "a sentence view was posted");
    return m.view!;
  }

  function applyEdit(text: string, e: Edit): string {
    const cps = Array.from(text);
    return cps.slice(0, e.from).join("") + e.text + cps.slice(e.to).join("");
  }

  suiteSetup(async () => {
    ed = await openChapter(FILE);
    x = await activate();
    ctl = (await vscode.commands.executeCommand("citeditor._sidebar")) as SidebarController;
    assert.ok(ctl && typeof ctl.handle === "function", "sidebar controller reachable");
    // open the view once (every test relies on the real webview reporting its renders)
    await vscode.commands.executeCommand("citeditor.focusSuggestions");
    await waitFor(() => ctl.received.some((m) => m.type === "ready"), 30000, "webview 'ready'");
    await vscode.window.showTextDocument(doc());
  });

  suiteTeardown(() => {
    console.log(`      [sidebar] current sentence published by feature A: ${aPublished}, by the test fallback: ${fallbackPublished}`);
  });

  test("the view resolves and the webview script runs (ready + rendered)", async () => {
    assert.strictEqual(ctl.resolveCount, 1);
    assert.ok(ctl.view, "view kept");
    const html = ctl.view!.webview.html;
    assert.match(html, /Content-Security-Policy/);
    assert.match(html, /script-src 'nonce-[a-z0-9]+'/);
    assert.match(html, /<script nonce="[a-z0-9]+" src="[^"]*media\/sidebar\/main\.js"/);
    await waitFor(() => ctl.received.some((m) => m.type === "ready"), 20000, "webview 'ready'");
    await waitFor(() => ctl.rendered, 10000, "first 'rendered'");
    await vscode.window.showTextDocument(doc());
  });

  test("moving the cursor into a sentence renders its cards (grouped, engine collapsed)", async () => {
    const sn = await snap();
    const u = pick(sn, (_u, l) => l.filter((m) => m.st === "open" && m.s.source !== "engine").length >= 2);
    await goTo(sn, u);
    const cards = await rendered();
    const v = lastView();
    assert.strictEqual(v.plain, u.plain);
    assert.strictEqual(v.line, u.line);
    assert.strictEqual(v.line, doc().positionAt(sn.off.toUtf16(u.start)).line + 1, "1-based editor line of the sentence");
    assert.strictEqual(v.file, FILE);
    const open = (sn.by.get(u.idx) ?? []).filter((m) => m.st === "open" && m.s.source !== "engine").map((m) => m.s.id);
    for (const id of open) assert.ok(cards.includes(id), `open card ${id} rendered`);
    // engine cards of blocks that have other cards stay collapsed
    for (const g of v.groups) if (g.main.length && g.engine.length) {
      assert.strictEqual(g.engineOpen, false);
      for (const c of g.engine) assert.ok(!cards.includes(c.id));
    }
    // moving within the sentence keeps it; moving to another sentence switches
    const sn2 = await snap();
    const other = sn2.seg.units.find((w) => w.idx > u.idx + 2 && w.kind === "sentence" && (sn2.by.get(w.idx) ?? []).length)!;
    await goTo(sn2, other);
    await rendered("render of the other sentence");
    assert.strictEqual(lastView().plain, other.plain);
  });

  test("a 'cite' message (Cite at end) produces the server's edit in the document and focuses the next open card", async () => {
    const sn = await snap();
    const u = pick(sn, (_u, l) => l.filter((m) => m.st === "open" && m.s.source !== "engine").length >= 2);
    const c = await goTo(sn, u);
    await rendered();
    const order = ctl.order();
    const id = order[0];
    const s = ctl.suggestions().find((m) => m.s.id === id)!.s;
    const before = doc().getText();
    const exp = await x.api.cite({ name: FILE, text: before, keys: [s.key], anchor: c.anchor,
      start: new OffsetMap(before).toCodePoint(doc().offsetAt(c.range.start)), mode: "end" });
    assert.ok(exp.edit, "server returned an edit");
    await ctl.handle({ type: "cite", id, where: "end" });
    const after = doc().getText();
    assert.strictEqual(after, applyEdit(before, exp.edit), "document = text + server edit");
    assert.match(exp.edit.text, new RegExp(`\\\\cite\\{${s.key}\\}`));
    // inside the sentence, before its final punctuation
    const at = after.indexOf(`\\cite{${s.key}}`, before.slice(0, doc().offsetAt(c.range.start)).length);
    assert.ok(at > doc().offsetAt(c.range.start) && at < doc().offsetAt(c.range.end) + exp.edit.text.length);
    assert.match(after.slice(at + `\\cite{${s.key}}`.length).trimStart(), /^[.;:!?)]|^\}/);
    // the server agrees it is cited now, the panel shows it cited, focus moved on
    const seg = await x.api.segment(FILE, after);
    assert.strictEqual(seg.suggestions[String(id)].st, "cited");
    assert.strictEqual(ctl.suggestions().find((m) => m.s.id === id)!.map.st, "cited");
    assert.notStrictEqual(ctl.focused, id);
    assert.ok(ctl.focused !== null && order.includes(ctl.focused));
  });

  test("At cursor inserts at the editor cursor", async () => {
    const sn = await snap();
    const u = pick(sn, (u, l) => l.some((m) => m.st === "open") && sn.text.slice(u.start, u.end).split(" ").length > 5);
    const raw = Array.from(sn.text).slice(u.start, u.end).join("");
    const cursorCp = u.start + raw.indexOf(" ", raw.indexOf(" ") + 1); // after the second word
    await goTo(sn, u, cursorCp);
    await rendered();
    const id = ctl.order()[0];
    const key = ctl.suggestions().find((m) => m.s.id === id)!.s.key;
    const before = doc().getText();
    await ctl.handle({ type: "cite", id, where: "cursor" });
    const after = doc().getText();
    const at = after.indexOf(`\\cite{${key}}`);
    const cur16 = sn.off.toUtf16(cursorCp);
    assert.ok(at >= cur16 - 1 && at <= cur16 + 2, `cite at ${at}, cursor at ${cur16}`);
    assert.strictEqual(after.slice(0, cur16 - 1), before.slice(0, cur16 - 1), "text before the cursor unchanged");
  });

  test("ticks: persisted per sentence, block button cites the block's ticked keys after its span in tick order", async () => {
    const sn = await snap();
    const u = pick(sn, (_u, l) => {
      const bySpan = new Map<string, number>();
      for (const m of l) if (m.st === "open" && m.so && m.s.span) bySpan.set(m.s.span, (bySpan.get(m.s.span) ?? 0) + 1);
      return [...bySpan.values()].some((n) => n >= 2);
    });
    await goTo(sn, u);
    await rendered();
    const v = lastView();
    const g = v.groups.find((g) => g.header === "span" && g.main.filter((c) => c.status === "open").length >= 2)!;
    assert.ok(g, "a span block with two open cards");
    const [c1, c2] = g.main.filter((c) => c.status === "open");
    await ctl.handle({ type: "tick", id: c2.id });
    await ctl.handle({ type: "tick", id: c1.id });
    assert.deepStrictEqual(ctl.ticked, [c2.key, c1.key]);
    await rendered();
    const g2 = lastView().groups.find((x) => x.id === g.id)!;
    assert.deepStrictEqual(g2.ticked, [c2.key, c1.key]);
    // leave the sentence and come back: ticks are still there (workspaceState)
    const sn2 = await snap();
    const other = sn2.seg.units.find((w) => w.idx !== u.idx && w.kind === "sentence" && (sn2.by.get(w.idx) ?? []).length)!;
    await goTo(sn2, other);
    assert.deepStrictEqual(ctl.ticked, []);
    await goTo(await snap(), u);
    assert.deepStrictEqual(ctl.ticked, [c2.key, c1.key]);
    // block button
    const before = doc().getText();
    const sr = sn.by.get(u.idx)!.find((m) => m.s.id === c1.id)!.sr!;
    await ctl.handle({ type: "citeGroup", group: g.id });
    const after = doc().getText();
    const cite = `\\cite{${c2.key},${c1.key}}`;
    const at = after.indexOf(cite);
    assert.ok(at >= 0, `${cite} inserted`);
    const spanEnd = sn.off.toUtf16(sr[1]);
    assert.ok(at >= spanEnd && at <= spanEnd + 1, `after the span (span end ${spanEnd}, cite at ${at})`);
    assert.strictEqual(after.length - before.length, cite.length + (after[at - 1] === "~" && before[at - 1] !== "~" ? 1 : 0));
    assert.deepStrictEqual(ctl.ticked, [], "ticks of the block cleared");
  });

  test("skip / reject change the status on the server and hide the card; reopen restores", async () => {
    const sn = await snap();
    const u = pick(sn, (_u, l) => l.filter((m) => m.st === "open" && m.s.source !== "engine").length >= 3);
    await goTo(sn, u);
    const cards = await rendered();
    const [a, b] = cards;
    await ctl.handle({ type: "status", id: a, status: "skipped" });
    await ctl.handle({ type: "status", id: b, status: "rejected" });
    const d = await x.api.data(FILE);
    assert.strictEqual(d.suggestions.find((s) => s.id === a)!.status, "skipped");
    assert.strictEqual(d.suggestions.find((s) => s.id === b)!.status, "rejected");
    const now = await rendered("render without the skipped/rejected cards");
    assert.ok(!now.includes(a) && !now.includes(b));
    assert.ok(ctl.focused !== null && ctl.focused !== a && ctl.focused !== b, "focus moved to an open card");
    // Show skipped shows them again, Reopen restores
    await ctl.handle({ type: "toggleSkipped" });
    const all = await rendered("render with skipped");
    assert.ok(all.includes(a) && all.includes(b));
    await ctl.handle({ type: "status", id: a, status: "open" });
    await ctl.handle({ type: "status", id: b, status: "open" });
    await ctl.handle({ type: "toggleSkipped" });
    const d2 = await x.api.data(FILE);
    assert.strictEqual(d2.suggestions.find((s) => s.id === a)!.status, "open");
    assert.strictEqual(d2.suggestions.find((s) => s.id === b)!.status, "open");
  });

  test("commands: nextCard / prevCard / toggleSelectCard / skipCard / citeFocusedAtEnd", async () => {
    const sn = await snap();
    const u = pick(sn, (_u, l) => l.filter((m) => m.st === "open" && m.s.source !== "engine").length >= 3);
    await goTo(sn, u);
    const cards = await rendered();
    await vscode.commands.executeCommand("citeditor.nextCard");
    assert.strictEqual(ctl.focused, cards[0]);
    await vscode.commands.executeCommand("citeditor.nextCard");
    assert.strictEqual(ctl.focused, cards[1]);
    await rendered("render with the focused card");
    await vscode.commands.executeCommand("citeditor.prevCard");
    assert.strictEqual(ctl.focused, cards[0]);
    const key0 = ctl.suggestions().find((m) => m.s.id === cards[0])!.s.key;
    await vscode.commands.executeCommand("citeditor.toggleSelectCard");
    assert.deepStrictEqual(ctl.ticked, [key0]);
    await vscode.commands.executeCommand("citeditor.toggleSelectCard");
    assert.deepStrictEqual(ctl.ticked, []);
    await vscode.commands.executeCommand("citeditor.skipCard");
    assert.strictEqual((await x.api.data(FILE)).suggestions.find((s) => s.id === cards[0])!.status, "skipped");
    assert.strictEqual(ctl.focused, cards[1]);
    await ctl.handle({ type: "status", id: cards[0], status: "open" });
    ctl.focus(cards[1], false);
    const key1 = ctl.suggestions().find((m) => m.s.id === cards[1])!.s.key;
    await vscode.commands.executeCommand("citeditor.citeFocusedAtEnd");
    assert.ok(doc().getText().includes(`\\cite{${key1}}`), "Alt+Enter command cited the focused card");
  });

  test("PDF link opens the built-in viewer at the card's page (quote passed for highlighting)", async () => {
    const sn = await snap();
    const u = pick(sn, (_u, l) => l.some((m) => m.s.has_pdf && m.s.page && m.st === "open" && m.s.source !== "engine"));
    await goTo(sn, u);
    await rendered();
    const card = lastView().groups.flatMap((g) => g.main).find((c) => c.hasPdf && c.page)!;
    const pdf = (await vscode.commands.executeCommand("citeditor._pdf")) as {
      onStatus: vscode.Event<{ key: string; page: number; numPages: number; error?: string }> };
    const st = new Promise<{ key: string; page: number; numPages: number; error?: string }>((resolve) => {
      const d = pdf.onStatus((s) => { if (s.key === card.key) { d.dispose(); resolve(s); } });
    });
    await ctl.handle({ type: "openPdf", key: card.key, page: card.page });
    await ctl.handle({ type: "openLink", url: "file:///etc/passwd" }); // not a DOI/arXiv link: ignored
    const s = await Promise.race([st, new Promise<never>((_, j) => setTimeout(() => j(new Error("viewer did not report")), 45000))]);
    assert.ok(!s.error, s.error);
    assert.strictEqual(s.page, card.page);
    assert.ok(s.numPages >= card.page!);
  });

  test("selecting >= 2 words of the sentence opens the Selection box; cite after selection merges; add as span suggestion", async () => {
    const sn = await snap();
    const u = pick(sn, (u) => /^[A-Za-z ,]+$/.test(Array.from(sn.text).slice(u.start, u.start + 40).join("")));
    await goTo(sn, u);
    await rendered();
    const raw = Array.from(sn.text).slice(u.start, u.end).join("");
    const words = raw.split(" ");
    const selText = words.slice(0, 4).join(" ");
    const a = posOf(sn, u.start), b = posOf(sn, u.start + Array.from(selText).length);
    // a one-word selection does nothing
    ed.selection = new vscode.Selection(a, posOf(sn, u.start + words[0].length));
    await sleep(1200);
    assert.ok(!ctl.sel || ctl.sel.anchor !== u.norm, "no box for one word");
    ed.selection = new vscode.Selection(a, b);
    await waitFor(() => ctl.sel?.anchor === u.norm && ctl.sel.status === "done", 30000, "live selection result");
    const L = ctl.sel!;
    assert.strictEqual(L.text, selText.replace(/\s+/g, " ").trim());
    assert.ok(L.results.length >= 3, `results (${L.results.length})`);
    const keys = await waitFor(() => {
      const r = ctl.rendered;
      return r && r.selCards.length === L.results.length && r.selCards;
    }, 10000, "selection cards rendered");
    assert.deepStrictEqual(keys, L.results.map((r) => r.key));
    assert.strictEqual(lastView().selection!.text, L.text);

    const [k0, k1, k2] = keys;
    const selEnd16 = doc().offsetAt(b);
    await ctl.handle({ type: "selCite", key: k0 });
    let t = doc().getText();
    const at = t.indexOf(`\\cite{${k0}}`, selEnd16 - 1);
    assert.ok(at >= selEnd16 && at <= selEnd16 + 1, `cite right after the selection (${at} vs ${selEnd16})`);
    await ctl.handle({ type: "selTick", key: k1 });
    await ctl.handle({ type: "selTick", key: k2 });
    assert.deepStrictEqual(ctl.sel!.ticked, [k1, k2]);
    await ctl.handle({ type: "selCiteTicked" });
    t = doc().getText();
    assert.ok(t.includes(`\\cite{${k0},${k1},${k2}}`), "ticked cites merged into the same \\cite after the selection");
    assert.deepStrictEqual(ctl.sel!.ticked, []);

    // Add as span suggestion -> a manual suggestion for the selected span, shown as a card
    const k3 = L.results.findIndex((r) => ![k0, k1, k2].includes(r.key));
    const before = (await x.api.data(FILE)).suggestions.length;
    await ctl.handle({ type: "selAdd", k: k3 });
    const d = await x.api.data(FILE);
    assert.strictEqual(d.suggestions.length, before + 1);
    const added = d.suggestions.find((s) => s.key === L.results[k3].key && s.span === selPlain(L.text))!;
    assert.ok(added, "suggestion stored with the selected span");
    assert.strictEqual(added.source, "manual");
    assert.strictEqual(added.anchor, ctl.current!.anchor);
    await waitFor(() => ctl.rendered?.cards.includes(added.id), 10000, "new card rendered");

    // the box closes with ×
    await ctl.handle({ type: "selClose" });
    assert.strictEqual(ctl.sel, undefined);
    assert.strictEqual(lastView().selection, null);
  });

  test("showOrphaned attaches an orphaned suggestion to the current sentence", async () => {
    let sn = await snap();
    const victim = pick(sn, (_u, l) => l.length >= 1);
    const ids = new Set((sn.by.get(victim.idx) ?? []).map((m) => m.s.id));
    // replace the sentence's text entirely -> its suggestions become orphans
    const we = new vscode.WorkspaceEdit();
    we.replace(doc().uri, new vscode.Range(posOf(sn, victim.start), posOf(sn, victim.end)),
      "Zebras quietly juggle seventeen purple accordions beneath an upside down lighthouse.");
    assert.ok(await vscode.workspace.applyEdit(we));
    sn = await snap();
    const orphan = sn.sugg.find((s) => ids.has(s.id) && sn.seg.suggestions[String(s.id)].u === null)!;
    assert.ok(orphan, "an orphan exists");
    const target = pick(sn, (_u, l) => l.length >= 1);
    await goTo(sn, target);
    const got = await vscode.commands.executeCommand<number>("citeditor.showOrphaned", { id: orphan.id });
    assert.strictEqual(got, orphan.id);
    const d = await x.api.data(FILE);
    assert.strictEqual(d.suggestions.find((s) => s.id === orphan.id)!.anchor, target.norm);
    await waitFor(() => ctl.suggestions().some((m) => m.s.id === orphan.id), 10000, "attached card in the panel");
    const seg = await x.api.segment(FILE, doc().getText());
    assert.strictEqual(seg.suggestions[String(orphan.id)].u, seg.anchors[target.norm]);
  });

  test("server stop shows the not-running state; restart renders the sentence again", async () => {
    const pid = x.server.pid!;
    await vscode.commands.executeCommand("citeditor.stopServer");
    await waitFor(() => ctl.rendered?.empty, 10000, "empty render");
    const m = ctl.posted[ctl.posted.length - 1];
    assert.match(m.empty, /not running/);
    await waitFor(() => !alive(pid), 10000, "server exit");
    await vscode.commands.executeCommand("citeditor.restartServer");
    recordPid(x.server.pid);
    await vscode.window.showTextDocument(doc());
    const sn = await snap();
    const u = sn.seg.units.find((w) => w.kind === "sentence" && (sn.by.get(w.idx) ?? []).some((m) => m.st === "open"))!;
    await goTo(sn, u);
    await rendered("render after restart");
  });
});
