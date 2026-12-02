/**
 * Feature A in the real extension host: segmentation of an open chapter, gutter decorations, the current
 * sentence, cite code actions (end / after span / at cursor, merging into an existing \cite), navigation,
 * re-segmentation on edits, data-version refresh, and code points vs UTF-16 offsets.
 */
import * as assert from "assert";
import * as vscode from "vscode";
import type { CiteditorExports } from "../../../src/extension";
import type { DocAnalysis } from "../../../src/state";
import type { CiteResult, MarksDebug } from "../../../src/features/editorMarks";
import { activate, openChapter, sleep, waitFor } from "../helpers";

const DEBUG = "citeditor._marksDebug";

suite("editorMarks", () => {
  let x: CiteditorExports;
  let ed: vscode.TextEditor;
  let doc: vscode.TextDocument;

  /** analysis for the document's current version (waits for the debounced/automatic run) */
  const analysed = (what = "analysis") => waitFor(() => {
    const a = x.state.getAnalysis(doc.uri);
    return a && a.docVersion === doc.version ? a : undefined;
  }, 20000, what);
  const debug = async (): Promise<MarksDebug> =>
    (await vscode.commands.executeCommand<MarksDebug>(DEBUG, doc.uri.toString()))!;
  const pos = (a: DocAnalysis, cp: number) => doc.positionAt(a.offsets.toUtf16(cp));
  const openOf = (a: DocAnalysis, i: number, engine = false) => a.data.suggestions.filter((s) => {
    const m = a.segment.suggestions[String(s.id)];
    return m && m.u === i && m.st === "open" && (engine || s.source !== "engine");
  });
  const codeActions = async (p: vscode.Position) =>
    (await vscode.commands.executeCommand<vscode.CodeAction[]>("vscode.executeCodeActionProvider", doc.uri,
      new vscode.Range(p, p))) ?? [];
  const ours = (cas: vscode.CodeAction[]) => cas.filter((c) => c.command?.command.startsWith("citeditor.cite"));
  const place = async (p: vscode.Position) => {
    ed.selection = new vscode.Selection(p, p);
    await sleep(50);
  };
  const runAction = async (ca: vscode.CodeAction) =>
    vscode.commands.executeCommand<CiteResult>(ca.command!.command, ...(ca.command!.arguments ?? []));

  suiteSetup(async () => {
    ed = await openChapter("02.tex");
    doc = ed.document;
    x = await activate();
  });

  suiteTeardown(async () => {
    // throw away the edits (files.autoSave is off in the fixture; the server never writes .tex)
    if (doc.isDirty) {
      await vscode.window.showTextDocument(doc);
      await vscode.commands.executeCommand("workbench.action.files.revert");
    }
  });

  test("open chapter is segmented and published on the state bus", async () => {
    const a = await analysed();
    assert.strictEqual(a.file, "02.tex");
    assert.strictEqual(a.text, doc.getText());
    assert.ok(a.segment.units.length > 15, `units: ${a.segment.units.length}`);   // synthetic 02.tex: 22
    assert.ok(a.data.suggestions.length > 100, "imported suggestions in data");
    const last = a.segment.units[a.segment.units.length - 1];
    // unit offsets map into the document: the unit's plain text starts like its raw text
    const raw = doc.getText(new vscode.Range(pos(a, last.start), pos(a, last.end)));
    assert.ok(raw.length > 0 && raw.includes(last.plain.split(" ")[0]), `raw ${raw.slice(0, 60)} / ${last.plain.slice(0, 60)}`);
  });

  test("gutter decorations: open / engine / done / needs per line, as computed from the server data", async () => {
    const a = await analysed();
    const d = await waitFor(async () => { const r = await debug(); return r.analysedVersion === doc.version && r; },
      10000, "decorations");
    assert.strictEqual(d.units, a.segment.units.length);
    const all = [...d.lines.open, ...d.lines.engine, ...d.lines.done, ...d.lines.needs];
    assert.strictEqual(new Set(all).size, all.length, "one mark per line");
    assert.ok(d.lines.open.length > 5, `open lines: ${d.lines.open.length}`);
    assert.ok(d.lines.done.length > 0, "some sentences are fully handled (cited)");
    assert.ok(d.lines.needs.length + d.lines.engine.length > 0, "needs/engine marks present");
    // independent check: every unit with an open non-engine suggestion has a blue dot on its first line
    const expectOpen = new Set<number>();
    a.segment.units.forEach((u, i) => {
      if (openOf(a, i).length) expectOpen.add(pos(a, u.start).line);
    });
    assert.deepStrictEqual([...expectOpen].sort((p, q) => p - q), [...d.lines.open].sort((p, q) => p - q));
    // and a line with only cited suggestions is green
    const citedOnly = a.segment.units.findIndex((u, i) => {
      const ss = a.data.suggestions.filter((s) => a.segment.suggestions[String(s.id)]?.u === i);
      const line = pos(a, u.start).line;
      const sameLine = a.segment.units.filter((v) => pos(a, v.start).line === line).length === 1;
      return sameLine && ss.length > 0 && ss.every((s) => a.segment.suggestions[String(s.id)].st === "cited");
    });
    if (citedOnly >= 0) assert.ok(d.lines.done.includes(pos(a, a.segment.units[citedOnly].start).line));
  });

  /** a sentence ending in "~\cite{...}." with an open (non-engine) suggestion */
  function endCiteTarget(a: DocAnalysis) {
    const i = a.segment.units.findIndex((u, k) => /\\cite\{[^}]*\}\.$/.test(a.text.slice(a.offsets.toUtf16(u.start), a.offsets.toUtf16(u.end)))
      && openOf(a, k).some((s) => !u.cites.includes(s.key)));
    assert.ok(i >= 0, "fixture has a sentence ending in \\cite{..}. with open suggestions");
    return i;
  }

  test("cursor in a sentence publishes the current sentence; highlight + spans drawn", async () => {
    const a = await analysed();
    const i = endCiteTarget(a);
    const u = a.segment.units[i];
    await place(pos(a, u.start + 3));
    const cur = await waitFor(() => x.state.current?.unitIndex === i && x.state.current, 5000, "current sentence");
    assert.strictEqual(cur.anchor, u.norm);
    assert.strictEqual(cur.file, "02.tex");
    assert.ok(cur.range.isEqual(new vscode.Range(pos(a, u.start), pos(a, u.end))));
    assert.ok(cur.suggestions.length >= openOf(a, i).length);
    const d = await debug();
    assert.deepStrictEqual(d.current, { unitIndex: i, start: [cur.range.start.line, cur.range.start.character],
      end: [cur.range.end.line, cur.range.end.character] });
    // span highlights: one per distinct open span found in this sentence, with the span's text
    const withSpan = cur.suggestions.filter((s) => s.map.st === "open" && s.spanRange);
    assert.strictEqual(d.spans.length, new Set(withSpan.map((s) => `${s.spanRange!.start.line}:${s.spanRange!.start.character}`)).size);
    // move into another sentence with a found span and check the highlighted text equals the span (modulo tex)
    const j = a.segment.units.findIndex((_, k) => openOf(a, k).some((s) => s.span && a.segment.suggestions[String(s.id)].so));
    assert.ok(j >= 0);
    await place(pos(a, a.segment.units[j].start + 1));
    await waitFor(() => x.state.current?.unitIndex === j, 5000, "current = span sentence");
    const d2 = await debug();
    assert.ok(d2.spans.length > 0, "span highlighted");
    const spans = openOf(a, j).filter((s) => s.span && a.segment.suggestions[String(s.id)].so).map((s) => s.span!.toLowerCase());
    assert.ok(d2.spans.some((sp) => spans.some((t) => sp.text.toLowerCase().replace(/\s+/g, " ").includes(t.split(" ")[0]))),
      `highlighted ${JSON.stringify(d2.spans.map((s) => s.text))} vs spans ${JSON.stringify(spans)}`);
  });

  test("code action 'Cite <key> at end' merges into the existing \\cite", async () => {
    const a = await analysed();
    const i = endCiteTarget(a);
    const u = a.segment.units[i];
    await place(pos(a, u.start + 3));
    const cas = ours(await codeActions(pos(a, u.start + 3)));
    const ends = cas.filter((c) => / at end of sentence$/.test(c.title));
    assert.ok(ends.length >= 1 && ends.length <= 3, cas.map((c) => c.title).join(" | "));
    assert.ok(cas.every((c) => c.kind?.value === "quickfix.citeditor"));
    assert.ok(cas.some((c) => / at cursor$/.test(c.title)));
    const action = ends.find((c) => !u.cites.includes(c.title.split(" ")[1]))!;
    assert.ok(action, "an action for a key not yet cited");
    const key = action.title.split(" ")[1];
    assert.ok(openOf(a, i).some((s) => s.key === key), "offered key is an open suggestion of this sentence");

    const before = doc.getText();
    const raw = before.slice(u.start, u.end); // BMP-only text here: code points == UTF-16
    const m = /\\cite\{([^}]*)\}\.$/.exec(raw)!;
    const r = await runAction(action);
    assert.ok(r?.applied, `cite applied: ${r?.message}`);
    const close = u.start + m.index + "\\cite{".length + m[1].length;
    assert.strictEqual(doc.getText(), before.slice(0, close) + "," + key + before.slice(close));
    assert.ok(doc.getText().includes(`\\cite{${m[1]},${key}}.`));
    // re-analysed at once: the suggestion is now cited and no longer offered
    const a2 = await analysed("re-analysis after cite");
    const s = a2.data.suggestions.find((y) => y.key === key && a2.segment.suggestions[String(y.id)]?.u === i)!;
    assert.strictEqual(a2.segment.suggestions[String(s.id)].st, "cited");
    const again = ours(await codeActions(pos(a2, a2.segment.units[i].start + 3)));
    assert.ok(!again.some((c) => c.title.startsWith(`Cite ${key} `)), "cited key not offered again");
    assert.ok(x.state.current?.suggestions.some((y) => y.s.key === key && y.map.st === "cited"), "current refreshed");
  });

  test("code action 'Cite <key> after “span”' inserts right after the span", async () => {
    const a = await analysed();
    let target: { i: number; key: string; sr: [number, number] } | undefined;
    for (let i = 0; i < a.segment.units.length && !target; i++) {
      const u = a.segment.units[i];
      for (const s of openOf(a, i)) {
        const m = a.segment.suggestions[String(s.id)];
        // span not at the sentence end (else the server cites at the end) and no \cite right after it
        if (s.span && m.so && m.sr && m.sr[1] < u.end - 5 && !/^[\s~]*\\cite/.test(a.text.slice(m.sr[1], m.sr[1] + 12))
          && !u.cites.includes(s.key)) {
          target = { i, key: s.key, sr: m.sr };
          break;
        }
      }
    }
    assert.ok(target, "a sentence with a span suggestion");
    const u = a.segment.units[target.i];
    const cas = ours(await codeActions(pos(a, u.start + 1)));
    let ca = cas.find((c) => c.title.startsWith(`Cite ${target!.key} after “`));
    if (!ca) {
      // not among the top suggestions: same command, as the action would call it
      ca = new vscode.CodeAction("x");
      ca.command = { title: "x", command: "citeditor.citeAfterSpan", arguments: [{ uri: doc.uri.toString(),
        unitIndex: target.i, anchor: u.norm, keys: [target.key],
        span: a.data.suggestions.find((s) => s.key === target!.key && a.segment.suggestions[String(s.id)].u === target!.i)!.span }] };
    }
    const before = doc.getText();
    const r = (await runAction(ca))!;
    assert.ok(r.applied, r.message);
    const e = r.edit!;
    assert.ok(e.from >= target.sr[1] && e.from <= target.sr[1] + 3, `inserted at ${e.from}, span ends ${target.sr[1]}`);
    assert.match(e.text, new RegExp(`^~?\\\\cite\\{${target.key}\\}$`));
    assert.strictEqual(doc.getText(), before.slice(0, e.from) + e.text + before.slice(e.to));
    await analysed();
  });

  test("code action 'Cite <key> at cursor' inserts at the cursor", async () => {
    const a = await analysed();
    const i = a.segment.units.findIndex((u, k) => openOf(a, k).length > 0 && / [a-z]{4,} /.test(a.text.slice(u.start, u.end)));
    const u = a.segment.units[i];
    const raw = a.text.slice(u.start, u.end);
    const w = / ([a-z]{4,}) /.exec(raw)!;
    const cp = u.start + w.index + 1 + w[1].length; // right after a word, before a space
    await place(pos(a, cp));
    const ca = ours(await codeActions(pos(a, cp))).find((c) => / at cursor$/.test(c.title))!;
    assert.ok(ca, "at cursor action");
    const key = ca.title.split(" ")[1];
    const before = doc.getText();
    const r = (await runAction(ca))!;
    assert.ok(r.applied, r.message);
    assert.strictEqual(doc.getText(), before.slice(0, cp) + `~\\cite{${key}}` + before.slice(cp));
    await analysed();
  });

  test("'More…' action for sentences with more than three open suggestions", async () => {
    const a = await analysed();
    const i = a.segment.units.findIndex((_, k) => new Set(openOf(a, k, true).map((s) => s.key)).size > 3);
    assert.ok(i >= 0);
    const cas = ours(await codeActions(pos(a, a.segment.units[i].start + 1)));
    assert.strictEqual(cas.filter((c) => / at end of sentence$/.test(c.title)).length, 3);
    const more = cas.find((c) => c.command?.command === "citeditor.citeMore");
    assert.ok(more && /^More citation suggestions \(\d+ more\)…$/.test(more.title), cas.map((c) => c.title).join(" | "));
    // the 4th-best key through the same command, non-interactively (keys + mode given)
    const shown = new Set(cas.map((c) => c.title.split(" ")[1]));
    const fourth = openOf(a, i, true).find((s) => !shown.has(s.key) && !a.segment.units[i].cites.includes(s.key))!;
    const r = (await vscode.commands.executeCommand<CiteResult>("citeditor.citeMore",
      { ...more!.command!.arguments![0], keys: [fourth.key], mode: "end" }))!;
    assert.ok(r.applied, r.message);
    assert.ok(doc.getText().includes(fourth.key));
    await analysed();
  });

  test("next/prev sentence and next open sentence move the cursor and the current sentence", async () => {
    const a = await analysed();
    const k = 10;
    await place(pos(a, a.segment.units[k].start));
    await waitFor(() => x.state.current?.unitIndex === k, 5000, "start unit");
    assert.strictEqual(await vscode.commands.executeCommand("citeditor.nextSentence"), k + 1);
    assert.ok(ed.selection.active.isEqual(pos(a, a.segment.units[k + 1].start)));
    assert.strictEqual(x.state.current?.unitIndex, k + 1);
    assert.strictEqual(await vscode.commands.executeCommand("citeditor.prevSentence"), k);
    assert.ok(ed.selection.active.isEqual(pos(a, a.segment.units[k].start)));
    const n = await vscode.commands.executeCommand<number>("citeditor.nextOpenSentence");
    const firstOpen = a.segment.units.findIndex((_, j) => j > k && openOf(a, j).length > 0);
    assert.strictEqual(n, firstOpen);
    assert.strictEqual(x.state.current?.unitIndex, firstOpen);
  });

  test("editing re-segments (debounced) and moves the marks", async () => {
    const a = await analysed();
    const d0 = await debug();
    const i = a.segment.units.findIndex((u, k) => openOf(a, k).length > 0 && pos(a, u.start).character === 0);
    const line = pos(a, a.segment.units[i].start).line;
    assert.ok(d0.lines.open.includes(line));
    const n0 = a.segment.units.length;
    assert.ok(await ed.edit((b) => b.insert(new vscode.Position(line, 0), "A completely new sentence goes here.\n\n")));
    const a2 = await analysed("re-segmentation after typing");
    assert.notStrictEqual(a2, a);
    assert.strictEqual(a2.segment.units.length, n0 + 1);
    const d1 = await waitFor(async () => { const r = await debug(); return r.analysedVersion === doc.version && r; }, 5000, "redraw");
    assert.ok(d1.lines.open.includes(line + 2), "mark moved down with its sentence");
    assert.ok(!d1.lines.open.includes(line) || d0.lines.open.includes(line - 2), "no mark on the new sentence");
  });

  test("a status change on the server (data version) refreshes the marks", async () => {
    const a = await analysed();
    // a line whose only marked unit has exactly one open suggestion in total and nothing else
    const i = a.segment.units.findIndex((u, k) => {
      const line = pos(a, u.start).line;
      const ss = a.data.suggestions.filter((s) => a.segment.suggestions[String(s.id)]?.u === k);
      return ss.length === 1 && openOf(a, k).length === 1 && u.cites.length === 0
        && a.segment.units.filter((v) => pos(a, v.start).line === line).length === 1
        && !a.data.sentence_notes.some((n) => n.needs_citation && a.segment.anchors[n.anchor] === k);
    });
    assert.ok(i >= 0, "a sentence with a single open suggestion");
    const line = pos(a, a.segment.units[i].start).line;
    assert.ok((await debug()).lines.open.includes(line));
    await x.api.setStatus(openOf(a, i)[0].id, "rejected"); // like the web UI / comments CLI would
    const d = await waitFor(async () => { const r = await debug(); return !r.lines.open.includes(line) && r; },
      15000, "mark update after the version poll");
    assert.ok(d.lines.done.includes(line), "rejected only -> handled (green)");
  });

  test("offsets: characters outside the BMP before the sentence (code points vs UTF-16)", async () => {
    assert.ok(await ed.edit((b) => b.insert(new vscode.Position(0, 0), "% 😀𝒜 emoji test\n")));
    const a = await analysed("re-segmentation after emoji");
    assert.ok(!a.offsets.identity);
    const i = endCiteTarget(a);
    const u = a.segment.units[i];
    const st = pos(a, u.start);
    assert.ok(doc.getText(new vscode.Range(st, pos(a, u.end))).endsWith("}."), "unit range maps correctly");
    const r = (await vscode.commands.executeCommand<CiteResult>("citeditor.citeAtEnd",
      { uri: doc.uri.toString(), unitIndex: i, anchor: u.norm, keys: ["EmojiTestKey2026"] }))!;
    assert.ok(r.applied, r.message);
    const after = doc.getText(new vscode.Range(st, doc.positionAt(doc.offsetAt(pos(a, u.end)) + "EmojiTestKey2026".length + 1)));
    assert.match(after, /,EmojiTestKey2026\}\.$/);
    assert.strictEqual(doc.getText().split("EmojiTestKey2026").length, 2, "inserted exactly once");
  });
});
