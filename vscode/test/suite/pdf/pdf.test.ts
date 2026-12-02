/**
 * PDF links: the built-in viewer tab opens the refengine PDF at the quote's page and highlights the quote (the webview
 * reports page, page count and highlighted spans); the hover's PDF link calls it; pdfViewer = "browser" keeps the old
 * server URL; a key without local PDF falls back to the server.
 */
import * as assert from "assert";
import * as vscode from "vscode";
import type { CiteditorExports } from "../../../src/extension";
import type { pdfTest as PdfTestHooks, PdfStatus } from "../../../src/features/pdfViewer";
import { activate, openChapter, waitFor } from "../helpers";

// synthetic pool (citeditor/tests/synth.py): Lomax2019 has a 4-page PDF in refengine/data/pdf with this passage on p. 2,
// and 02.tex cites it
const KEY = "Lomax2019";
const QUOTE = "The thermal conductivity of the suspended graphene samples was obtained with a heater and a sensor line.";

let pdfTest: typeof PdfTestHooks;

function nextStatus(key: string): Promise<PdfStatus> {
  return new Promise((resolve) => {
    const d = pdfTest.onStatus((s) => { if (s.key === key) { d.dispose(); resolve(s); } });
  });
}

suite("pdf", () => {
  let x: CiteditorExports;

  suiteSetup(async () => {
    await openChapter("02.tex");
    x = await activate();
    await waitFor(() => x.state.serverStatus === "ready", 60000, "server ready");
    pdfTest = (await vscode.commands.executeCommand("citeditor._pdf")) as typeof PdfTestHooks;
  });

  test("built-in viewer: opens at the page and highlights the quote", async () => {
    const st = nextStatus(KEY);
    assert.strictEqual(await vscode.commands.executeCommand("citeditor.openPdf", KEY, 2, QUOTE), true);
    const s = await Promise.race([st, new Promise<never>((_, j) => setTimeout(() => j(new Error("no status from viewer")), 45000))]);
    assert.ok(!s.error, s.error);
    assert.strictEqual(s.page, 2);
    assert.ok(s.numPages >= 4, `pages: ${s.numPages}`);
    assert.ok(s.highlights > 0, "quote highlighted");
    assert.ok(pdfTest.panel, "viewer panel open");
    assert.match(pdfTest.panel!.title, /Lomax2019 · p\. 2/);
  });

  test("same tab is reused; a quote that is not on the page gives 0 highlights, no error", async () => {
    const panel = pdfTest.panel;
    const st = nextStatus(KEY);
    await vscode.commands.executeCommand("citeditor.openPdf", KEY, 1, "zzzz this sentence is not in the paper at all zzzz");
    const s = await st;
    assert.strictEqual(pdfTest.panel, panel, "reused");
    assert.strictEqual(s.page, 1);
    assert.strictEqual(s.highlights, 0);
    assert.ok(!s.error);
  });

  test("pdfViewer = browser: server URL with #page", async () => {
    const cfg = vscode.workspace.getConfiguration("citeditor");
    await cfg.update("pdfViewer", "browser", vscode.ConfigurationTarget.Workspace);
    const opened: string[] = [];
    const orig = pdfTest.openExternal;
    pdfTest.openExternal = async (u) => (opened.push(u.toString(true)), true);
    try {
      await vscode.commands.executeCommand("citeditor.openPdf", KEY, 3, QUOTE);
    } finally {
      pdfTest.openExternal = orig;
      await cfg.update("pdfViewer", undefined, vscode.ConfigurationTarget.Workspace);
    }
    assert.deepStrictEqual(opened, [`${x.api.baseUrl}/pdf/${KEY}.pdf#page=3`]);
  });

  test("key without a local PDF falls back to the server; invalid keys are refused", async () => {
    const opened: string[] = [];
    const orig = pdfTest.openExternal;
    pdfTest.openExternal = async (u) => (opened.push(u.toString(true)), true);
    try {
      await vscode.commands.executeCommand("citeditor.openPdf", "NoSuchPaper1900", 1, "");
      assert.strictEqual(await vscode.commands.executeCommand("citeditor.openPdf", "../../etc/passwd", 1, ""), false);
    } finally {
      pdfTest.openExternal = orig;
    }
    assert.deepStrictEqual(opened, [`${x.api.baseUrl}/pdf/NoSuchPaper1900.pdf#page=1`]);
  });

  test("hover on a cited key with a PDF links to the viewer command (page + quote)", async () => {
    const ed = await openChapter("02.tex");
    const text = ed.document.getText();
    const m = /\\cite\{[^}]*\b(Lomax2019)\b/.exec(text);
    assert.ok(m, "fixture cites one of the test keys");
    const off = m!.index + m![0].length - 2;
    const hovers = await waitFor(async () => {
      const h = await vscode.commands.executeCommand<vscode.Hover[]>("vscode.executeHoverProvider", ed.document.uri, ed.document.positionAt(off));
      return h && h.length ? h : undefined;
    }, 30000, "hover");
    const md = hovers.flatMap((h) => h.contents).map((c) => (typeof c === "string" ? c : (c as vscode.MarkdownString).value)).join("\n");
    assert.match(md, /\(command:citeditor\.openPdf\?/);
    const arg = decodeURIComponent(/command:citeditor\.openPdf\?([^)]+)\)/.exec(md)![1]);
    const [key, page, quote] = JSON.parse(arg);
    assert.strictEqual(key, m![1]);
    assert.ok(page === null || typeof page === "number");
    assert.strictEqual(typeof quote, "string");
  });
});
