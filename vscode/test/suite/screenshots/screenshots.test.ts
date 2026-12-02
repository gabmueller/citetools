/**
 * Screenshots of the real extension with the synthetic test thesis (fixture copy of 02.tex + its imported suggestions):
 * the suggestions sidebar next to the editor (gutter marks, current sentence, span highlights) in a dark and a light
 * theme, the sidebar alone, the Selection box, and a \cite hover. Written to test/artifacts/ (web host only: the
 * headless driver test/webDriver.py takes the picture when the test logs a CITEDITOR_SCREENSHOT request).
 *
 * Also asserts what is visible: the sentence the sidebar shows is the one at the cursor, with span groups and cards.
 */
import * as assert from "assert";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import type { CiteditorExports } from "../../../src/extension";
import type { SidebarController } from "../../../src/features/sidebar";
import type { SentenceView } from "../../../src/features/sidebarProtocol";
import type { DocAnalysis } from "../../../src/state";
import { activate, EXT_ID, openChapter, sleep, waitFor } from "../helpers";

const FILE = "02.tex";
const SIDEBAR = ".part.auxiliarybar";   // the suggestions view is in the secondary side bar

suite("screenshots", function () {
  this.timeout(180000);
  let x: CiteditorExports;
  let ed: vscode.TextEditor;
  let ctl: SidebarController;
  let art = "";
  const shots: string[] = [];

  const lastView = (): SentenceView | undefined => {
    for (let i = ctl.posted.length - 1; i >= 0; i--) if (ctl.posted[i].type === "render") return ctl.posted[i].view ?? undefined;
    return undefined;
  };

  async function shot(name: string, selector?: string): Promise<void> {
    const file = path.join(art, name);
    const t0 = fs.existsSync(file) ? fs.statSync(file).mtimeMs : 0;
    await sleep(700); // let the workbench and the webview paint
    console.log(`CITEDITOR_SCREENSHOT ${JSON.stringify({ path: file, selector })}`);
    await waitFor(() => fs.existsSync(file) && fs.statSync(file).mtimeMs > t0 && fs.statSync(file).size > 10000, 30000,
      `screenshot ${name}`);
    shots.push(name);
  }

  async function theme(name: string): Promise<void> {
    await vscode.workspace.getConfiguration("workbench").update("colorTheme", name, vscode.ConfigurationTarget.Global);
    await sleep(800);
  }

  /** the sentence with the richest card set: several span groups, open review cards, a few engine ones */
  function richest(a: DocAnalysis) {
    let best: { u: DocAnalysis["segment"]["units"][number]; score: number } | undefined;
    for (const u of a.segment.units) {
      if (u.kind !== "sentence" || u.words < 12 || u.words > 40) continue;
      const ms = a.data.suggestions.filter((s) => a.segment.suggestions[String(s.id)]?.u === u.idx)
        .map((s) => ({ s, m: a.segment.suggestions[String(s.id)] }));
      const open = ms.filter(({ m }) => m.st === "open");
      const spans = new Set(open.filter(({ m }) => m.so).map(({ s }) => s.span)).size;
      const review = open.filter(({ s }) => s.source === "review").length;
      if (open.length < 2 || open.length > 12) continue;
      const score = Math.min(spans, 3) * 3 + Math.min(review, 4) * 2 + (u.cites.length ? 2 : 0) + (ms.some(({ s }) => s.quote) ? 2 : 0);
      if (!best || score > best.score) best = { u, score };
    }
    return best?.u;
  }

  suiteSetup(async function () {
    if (vscode.env.uiKind !== vscode.UIKind.Web) this.skip(); // the screenshot driver is the web host's
    art = path.join(vscode.extensions.getExtension(EXT_ID)!.extensionPath, "test", "artifacts");
    fs.mkdirSync(art, { recursive: true });
    ed = await openChapter(FILE);
    x = await activate();
    ctl = (await vscode.commands.executeCommand("citeditor._sidebar")) as SidebarController;
    await vscode.commands.executeCommand("citeditor.focusSuggestions");
    await waitFor(() => ctl.received.some((m) => m.type === "ready"), 30000, "suggestions webview ready");
    // quieter workbench for the pictures
    // the suggestions view is in the secondary (right) side bar: keep it, close the left one and the panel
    for (const c of ["workbench.action.closePanel", "workbench.action.closeSidebar", "notifications.clearAll"])
      await vscode.commands.executeCommand(c).then(undefined, () => undefined);
    await vscode.commands.executeCommand("citeditor.focusSuggestions");
  });

  suiteTeardown(() => console.log(`      [screenshots] ${shots.length} written to test/artifacts: ${shots.join(", ")}`));

  test("sidebar with the fixture 02.tex data next to the editor (dark + light), sidebar alone", async () => {
    const a = await waitFor(() => {
      const a = x.state.getAnalysis(ed.document.uri);
      return a && a.docVersion === ed.document.version ? a : undefined;
    }, 20000, "analysis");
    const u = richest(a);
    assert.ok(u, "a sentence with open suggestions");
    const p = ed.document.positionAt(a.offsets.toUtf16(u.start + 1));
    ed = await vscode.window.showTextDocument(ed.document, { preserveFocus: false });
    ed.selection = new vscode.Selection(p, p);
    ed.revealRange(new vscode.Range(p, p), vscode.TextEditorRevealType.InCenter);
    await waitFor(() => lastView()?.plain === u.plain && ctl.rendered && !ctl.rendered.empty, 15000, "sidebar renders the sentence");
    await vscode.commands.executeCommand("citeditor.nextCard"); // focus the first card: its span is highlighted
    await waitFor(() => ctl.focused !== null && ctl.rendered?.focused === ctl.focused, 5000, "focused card rendered");
    const v = lastView()!;
    assert.strictEqual(v.plain, u.plain, "the sidebar shows the sentence at the cursor");
    assert.ok(v.groups.flatMap((g) => g.main).length >= 2, "cards shown");

    await theme("Default Dark Modern");
    await shot("vscode-dark.png");
    await shot("sidebar-real-dark.png", SIDEBAR);
    await theme("Default Light Modern");
    await shot("vscode-light.png");
    await shot("sidebar-real-light.png", SIDEBAR);
    await theme("Default Dark Modern");
  });

  test("Selection box for words selected in the editor", async () => {
    const cur = x.state.current;
    assert.ok(cur, "current sentence");
    const text = ed.document.getText(cur.range);
    // a run of 3-5 plain words inside the sentence
    const m = /(?<=\s)[A-Za-z][a-z]+(?: [a-z][a-z-]+){2,4}/.exec(text.slice(10));
    assert.ok(m, "plain words in the sentence");
    const start = ed.document.offsetAt(cur.range.start) + 10 + m.index;
    ed.selection = new vscode.Selection(ed.document.positionAt(start), ed.document.positionAt(start + m[0].length));
    await waitFor(() => lastView()?.selection?.status === "done" && ctl.rendered, 60000, "selection results");
    await shot("sidebar-real-selection.png", SIDEBAR);
  });

  test("hover on a \\cite key", async () => {
    const t = ed.document.getText();
    const a = x.state.getAnalysis(ed.document.uri)!;
    // a cited key of a reviewed suggestion with a quote (the hover then shows it)
    const s = a.data.suggestions.find((s) => s.quote && s.in_bib && a.segment.suggestions[String(s.id)]?.st === "cited");
    const u = s ? a.segment.units[a.segment.suggestions[String(s.id)].u!] : undefined;
    const at = s && u ? t.indexOf(s.key, a.offsets.toUtf16(u.start)) : t.search(/\\cite\{[A-Za-z]/) + 6;
    assert.ok(at > 0);
    const p = ed.document.positionAt(at + 2);
    ed = await vscode.window.showTextDocument(ed.document, { preserveFocus: false });
    ed.selection = new vscode.Selection(p, p);
    ed.revealRange(new vscode.Range(p, p), vscode.TextEditorRevealType.InCenter);
    await sleep(500);
    await vscode.commands.executeCommand("editor.action.showHover");
    await sleep(1500);
    await shot("vscode-hover.png");
  });

  test("built-in PDF viewer next to the editor, quote highlighted", async () => {
    const pdf = (await vscode.commands.executeCommand("citeditor._pdf")) as {
      onStatus: vscode.Event<{ key: string; highlights: number }> };
    const st = new Promise<{ highlights: number }>((resolve) => {
      const d = pdf.onStatus((s) => { if (s.key === "Lomax2019") { d.dispose(); resolve(s); } });
    });
    // synthetic pool PDF (citeditor/tests/synth.py): passage 2 is on page 2
    await vscode.commands.executeCommand("citeditor.openPdf", "Lomax2019", 2,
      "The thermal conductivity of the suspended graphene samples was obtained with a heater and a sensor line.");
    assert.ok((await st).highlights > 0);
    await sleep(1500);
    await shot("vscode-pdf.png");
  });
});
