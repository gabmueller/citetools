/**
 * Cross-feature integration: all four features active in one extension host, against the server on the fixture copy.
 *
 *  - every declared command is registered once and no feature failed to register;
 *  - one citation's whole path: A's code action cites a pool key that is not in the bib -> B shows the card as cited
 *    -> C flags the key as missing from the bib -> VS Code saves -> D's bib-only sync appends the entry -> C's
 *    diagnostic clears and its hover says "in references.bib" -> B's cite chip turns in-bib. The .tex on disk is
 *    what VS Code saved (no server backup/tmp file);
 *  - a burst of single-character edits: A, B and C all settle on the final text (no stale debounce result);
 *  - server lifecycle with several callers: concurrent restarts, stop + restart, restart while starting -> exactly
 *    one server process group, status stays "ready", and A/B/C recover on the new server.
 */
import * as assert from "assert";
import { execFileSync } from "child_process";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import type { Unit } from "../../../src/api";
import type { CiteditorExports } from "../../../src/extension";
import type { hooks as HooksT } from "../../../src/features/bibSearch";
import type { SidebarController } from "../../../src/features/sidebar";
import type { CardView, SentenceView } from "../../../src/features/sidebarProtocol";
import type { DocAnalysis, ServerStatus } from "../../../src/state";
import { activate, alive, EXT_ID, openChapter, recordPid, sleep, waitFor } from "../helpers";

type Hooks = typeof HooksT;
const FILE = "02.tex";
const SRC = "citeditor";

suite("integration (A+B+C+D)", function () {
  this.timeout(180000);
  let x: CiteditorExports;
  let ed: vscode.TextEditor;
  let ctl: SidebarController;
  let h: Hooks;
  const doc = () => ed.document;

  const analysed = (what = "analysis of the current text"): Promise<DocAnalysis> => waitFor(() => {
    const a = x.state.getAnalysis(doc().uri);
    return a && a.docVersion === doc().version && a.text === doc().getText() ? a : undefined;
  }, 20000, what);
  const diagFor = (key: string) => vscode.languages.getDiagnostics(doc().uri)
    .find((d) => d.source === SRC && doc().getText(d.range) === key);
  const lastView = (): SentenceView | undefined => {
    for (let i = ctl.posted.length - 1; i >= 0; i--) if (ctl.posted[i].type === "render") return ctl.posted[i].view ?? undefined;
    return undefined;
  };
  const cardsOf = (v: SentenceView): CardView[] => v.groups.flatMap((g) => [...g.main, ...g.engine]);
  const hoverText = async (pos: vscode.Position) => {
    const hs = await vscode.commands.executeCommand<vscode.Hover[]>("vscode.executeHoverProvider", doc().uri, pos);
    return hs.flatMap((hv) => hv.contents.map((c) => (typeof c === "string" ? c : (c as vscode.MarkdownString).value))).join("\n");
  };
  async function focusAt(p: vscode.Position): Promise<void> {
    ed = await vscode.window.showTextDocument(doc(), { preserveFocus: false });
    ed.selection = new vscode.Selection(p, p);
  }
  /** process groups of citeditor servers started on this fixture (uv + its python share one group) */
  function serverGroups(): number[] {
    let pids: string[] = [];
    try {
      pids = execFileSync("pgrep", ["-f", `citeditor --import --tex-root ${x.config().texRoot}`], { encoding: "utf8" }).trim().split(/\s+/);
    } catch {
      return []; // pgrep exits 1 when nothing matches
    }
    const groups = new Set<number>();
    for (const p of pids.filter(Boolean)) {
      try {
        const g = Number(execFileSync("ps", ["-o", "pgid=", "-p", p], { encoding: "utf8" }).trim());
        if (g) groups.add(g);
      } catch {
        /* exited meanwhile */
      }
    }
    return [...groups].sort();
  }

  suiteSetup(async () => {
    ed = await openChapter(FILE);
    x = await activate();
    ctl = (await vscode.commands.executeCommand("citeditor._sidebar")) as SidebarController;
    h = (await vscode.commands.executeCommand<Hooks>("citeditor._bibSearchHooks"))!;
    assert.ok(ctl && h, "B and D test hooks reachable");
    await vscode.commands.executeCommand("citeditor.focusSuggestions");
    await waitFor(() => ctl.received.some((m) => m.type === "ready"), 30000, "suggestions webview ready");
    ed = await vscode.window.showTextDocument(doc());
  });

  test("every declared command is registered; no feature failed to register", async () => {
    const pkg = vscode.extensions.getExtension(EXT_ID)!.packageJSON as { contributes: { commands: { command: string }[] } };
    const all = new Set(await vscode.commands.getCommands(true));
    const declared = pkg.contributes.commands.map((c) => c.command);
    assert.ok(declared.length >= 23);
    for (const c of declared) assert.ok(all.has(c), `${c} registered`);
    for (const c of ["citeditor.citeAtEnd", "citeditor.citeAtCursor", "citeditor._addBibEntryForKey", "citeditor._sidebar",
      "citeditor._bibSearchHooks", "citeditor._marksDebug"]) assert.ok(all.has(c), `${c} registered`);
    // the output channel carries a line for every feature that failed in register(); there must be none
    await vscode.commands.executeCommand("citeditor.showOutput");
    const out = await waitFor(() => vscode.workspace.textDocuments.find((d) => d.uri.scheme === "output" &&
      /\[citeditor\] (starting|ready)/.test(d.getText()))?.getText(), 10000, "citeditor output channel");
    assert.ok(!/feature \w+ failed/.test(out), out.split("\n").filter((l) => /failed/.test(l)).join("\n"));
    ed = await vscode.window.showTextDocument(doc());
  });

  test("one cite end to end: A code action -> B cited card -> C missing-bib diagnostic -> save -> D bib sync -> C clears, B in bib",
    async () => {
      const a = await analysed();
      // pool keys not in the bib for which an entry can be generated offline
      const cand = [...new Set(a.data.suggestions.filter((s) => !s.in_bib && !s.placeholder && s.source !== "engine" &&
        /^[A-Za-z]+\d{4}$/.test(s.key) && !a.data.bib_keys.includes(s.key)).map((s) => s.key))];
      const info = (await x.api.post<{ keys: Record<string, { addable: boolean; same_as: string | null; in_bib: boolean;
        close: { in_bib: boolean }[] }> }>("/api/bib/keys", { keys: cand.slice(0, 200) })).keys;
      const addable = new Set(cand.filter((k) => info[k]?.addable && !info[k].same_as && !info[k].in_bib &&
        !(info[k].close ?? []).some((c) => c.in_bib)));
      assert.ok(addable.size, "an addable pool key among the suggestions");
      // a plain sentence whose code actions offer "Cite <addable key> at end of sentence"
      let unit: Unit | undefined, action: vscode.CodeAction | undefined, key = "";
      for (const u of a.segment.units.filter((u) => u.kind === "sentence" && !u.cites.length && u.words >= 6)) {
        const sids = a.data.suggestions.filter((s) => addable.has(s.key) &&
          a.segment.suggestions[String(s.id)]?.u === u.idx && a.segment.suggestions[String(s.id)]?.st === "open");
        if (!sids.length) continue;
        const p = doc().positionAt(a.offsets.toUtf16(u.start + 1));
        await focusAt(p);
        const cas = (await vscode.commands.executeCommand<vscode.CodeAction[]>("vscode.executeCodeActionProvider",
          doc().uri, new vscode.Range(p, p))) ?? [];
        action = cas.find((c) => sids.some((s) => c.title === `Cite ${s.key} at end of sentence`));
        if (action) {
          unit = u;
          key = sids.find((s) => action!.title === `Cite ${s.key} at end of sentence`)!.key;
          break;
        }
      }
      assert.ok(unit && action?.command, "a sentence offering an addable key");
      const sid = a.data.suggestions.find((s) => s.key === key && a.segment.suggestions[String(s.id)]?.u === unit!.idx)!.id;
      // B shows the sentence A published, with the card open
      await waitFor(() => ctl.current?.anchor === unit!.norm && lastView()?.plain === unit!.plain &&
        cardsOf(lastView()!).find((c) => c.id === sid)?.status === "open", 10000, "B renders the sentence, card open");
      assert.strictEqual(lastView()!.line, doc().positionAt(a.offsets.toUtf16(unit!.start)).line + 1,
        "B shows the sentence's 1-based editor line");

      await vscode.commands.executeCommand(action!.command!.command, ...(action!.command!.arguments ?? []));
      const after = await analysed("re-analysis after the cite");
      const nu = after.segment.units.find((u) => u.cites.includes(key));
      assert.ok(nu && nu.plain.startsWith(unit!.plain.slice(0, 25)), "the cite landed in that sentence");
      assert.ok(doc().isDirty, "the edit is in VS Code's buffer");
      // B: the card is cited, the cite chip is "not in bib"
      await waitFor(() => {
        const v = lastView();
        return v && cardsOf(v).find((c) => c.id === sid)?.status === "cited" &&
          v.cites.some((c) => c.key === key && !c.inBib);
      }, 10000, "B: card cited, chip not in bib");
      // C: missing-bib diagnostic for the key, with the 'entry can be added' message
      const d = await waitFor(() => diagFor(key), 10000, "C: diagnostic for the new key");
      assert.match(d.message, /entry can be added/);

      // VS Code saves -> D syncs the bib (bib-only endpoint)
      const bibBefore = fs.readFileSync(x.config().bib, "utf8");
      const n = h.syncs.length;
      assert.ok(await doc().save(), "VS Code saved");
      await waitFor(() => h.syncs.length > n && h.syncs[h.syncs.length - 1].result, 30000, "D: bib sync after save");
      await h.idle();
      const sync = h.syncs[h.syncs.length - 1].result!;
      assert.deepStrictEqual(sync.bib.added.map((e) => e.key), [key]);
      const bibAfter = fs.readFileSync(x.config().bib, "utf8");
      assert.ok(bibAfter.startsWith(bibBefore.trimEnd()) && new RegExp(`@\\w+\\{${key},`).test(bibAfter), "entry appended");
      const onDisk = fs.readFileSync(path.join(x.config().texRoot, FILE), "utf8");
      assert.strictEqual(onDisk, doc().getText(), ".tex on disk = what VS Code saved");
      const chapters = fs.readdirSync(x.config().texRoot);
      assert.ok(!chapters.some((f) => f.endsWith(".tmp")), "no server tmp file");

      // C clears, hover says in references.bib; B's chip turns in-bib
      await waitFor(() => !diagFor(key), 15000, "C: diagnostic gone after the bib sync");
      const at = doc().getText().indexOf(key, doc().offsetAt(doc().positionAt(after.offsets.toUtf16(nu!.start))));
      assert.match(await hoverText(doc().positionAt(at + 1)), /in references\.bib/);
      await waitFor(() => lastView()?.cites.some((c) => c.key === key && c.inBib), 15000, "B: cite chip in bib");
    });

  test("a burst of single-character edits: A, B and C settle on the final text", async () => {
    let a = await analysed();
    const u = a.segment.units.filter((u) => u.kind === "sentence" && u.words >= 6 && !u.cites.length)[3];
    const endPos = doc().positionAt(a.offsets.toUtf16(u.end));
    await focusAt(endPos);
    const typed = " Typed fast~\\cite{Qzxq1999}";
    let off = doc().offsetAt(endPos);
    for (const ch of typed) {
      assert.ok(await ed.edit((e) => e.insert(doc().positionAt(off), ch)));
      off += ch.length;
    }
    const caret = doc().positionAt(off - 3);
    ed.selection = new vscode.Selection(caret, caret);
    a = await analysed("A: analysis of the final text");
    // C: a diagnostic for the whole key only (none left from a half-typed key)
    await waitFor(() => diagFor("Qzxq1999"), 10000, "C: diagnostic for the typed key");
    await sleep(800);
    const ours = vscode.languages.getDiagnostics(doc().uri).filter((d) => d.source === SRC);
    assert.ok(ours.every((d) => /^[A-Za-z][\w:.-]*$/.test(doc().getText(d.range)) && !/^Qzxq1?9?9?$/.test(doc().getText(d.range))),
      ours.map((d) => doc().getText(d.range)).join(","));
    // A + B: the current sentence is the edited one, and B rendered its final text
    await waitFor(() => x.state.current?.plain.includes("Typed fast") && ctl.current?.plain.includes("Typed fast") &&
      lastView()?.plain.includes("Typed fast") && lastView()?.cites.some((c) => c.key === "Qzxq1999"), 10000,
    "A/B: current sentence = the typed text");
    assert.strictEqual(x.state.getAnalysis(doc().uri)!.text, doc().getText());
  });

  test("server lifecycle with several callers: one process group, status stays ready, features recover", async () => {
    const statuses: ServerStatus[] = [];
    const sub = x.state.onDidChangeServer((s) => statuses.push(s));
    const pids = new Set<number>([x.server.pid!]);
    const track = () => {
      if (x.server.pid) {
        pids.add(x.server.pid);
        recordPid(x.server.pid);
      }
    };
    try {
      const pid0 = x.server.pid!;
      // three restarts at once (e.g. a settings change while the user clicks Restart)
      await Promise.all([1, 2, 3].map(() => vscode.commands.executeCommand("citeditor.restartServer")));
      track();
      assert.strictEqual(x.state.serverStatus, "ready");
      assert.ok(!alive(pid0), "old server gone");
      assert.deepStrictEqual(serverGroups(), [x.server.pid], "exactly one server process group");

      // stop and restart without waiting for the stop
      await Promise.all([vscode.commands.executeCommand("citeditor.stopServer"),
        vscode.commands.executeCommand("citeditor.restartServer")]);
      track();
      await waitFor(() => x.state.serverStatus === "ready", 60000, "ready after stop + restart");
      track();
      assert.deepStrictEqual(serverGroups(), [x.server.pid], "one group after stop + restart");

      // restart while a start is still in progress: the superseded start must not leave a process or an error
      const first = vscode.commands.executeCommand("citeditor.restartServer");
      await waitFor(() => x.state.serverStatus === "starting", 10000, "a start in progress");
      track();
      await vscode.commands.executeCommand("citeditor.restartServer");
      await first;
      track();
      assert.strictEqual(x.state.serverStatus, "ready");
      const mark = statuses.length;
      await sleep(1500); // a late failure of the superseded start would show up here
      assert.deepStrictEqual(statuses.slice(mark), [], "no status change after the final ready");
      assert.strictEqual(x.state.serverStatus, "ready");
      assert.ok(!statuses.includes("error"), `statuses: ${statuses.join(",")}`);
      assert.deepStrictEqual(serverGroups(), [x.server.pid], "one group after restart-during-start");
      for (const p of pids) if (p !== x.server.pid) assert.ok(!alive(p), `old server ${p} gone`);
    } finally {
      sub.dispose();
    }

    // the features recover on the new server
    const before = x.state.getAnalysis(doc().uri);
    await vscode.commands.executeCommand("citeditor.refreshDocument");
    await waitFor(() => {
      const a = x.state.getAnalysis(doc().uri);
      return a && a !== before && a.text === doc().getText();
    }, 20000, "A: re-analysis on the new server");
    const n = await vscode.commands.executeCommand<number>("citeditor.refreshDiagnostics");
    assert.ok(typeof n === "number" && n >= 1);
    assert.ok(diagFor("Qzxq1999"), "C: diagnostics recomputed on the new server");
    const a = await analysed();
    const u = a.segment.units.find((u) => u.kind === "sentence" && (a.data.suggestions.some((s) =>
      a.segment.suggestions[String(s.id)]?.u === u.idx && a.segment.suggestions[String(s.id)]?.st === "open" &&
      s.source !== "engine")))!;
    await focusAt(doc().positionAt(a.offsets.toUtf16(u.start + 1)));
    await waitFor(() => lastView()?.plain === u.plain && cardsOf(lastView()!).length > 0 && ctl.rendered &&
      !ctl.rendered.empty, 15000, "B: renders cards from the new server");
  });
});
