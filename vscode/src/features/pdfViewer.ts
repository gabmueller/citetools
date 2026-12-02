/**
 * PDF links (sidebar cards, hover): open the refengine PDF of a paper.
 *  - builtin (default): a VS Code tab with pdf.js, at the quote's page, the quote highlighted. The extension reads the
 *    file itself (it runs where the PDFs are, also over Remote-SSH) and posts the bytes, so no URL or port is involved.
 *  - latex-workshop: LaTeX Workshop's PDF viewer (custom editor "latex-workshop-pdf-hook"), no page jump.
 *  - browser: the citeditor server's /pdf/<key>.pdf#page=N via env.openExternal (the old behaviour).
 * Command: citeditor.openPdf(key, page?, quote?).
 */
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import { Deps } from "../deps";

const KEY_RE = /^[A-Za-z0-9_:+.\-]+$/;

export interface PdfStatus {
  key: string;
  page: number;
  numPages: number;
  /** text spans highlighted for the quote (0 = quote not found on the page) */
  highlights: number;
  error?: string;
}

let ctxRef: vscode.ExtensionContext | undefined;
let depsRef: Deps | undefined;
let panel: vscode.WebviewPanel | undefined;
let ready = false;
let pending: unknown;
let lastStatus: PdfStatus | undefined;
const statusEmitter = new vscode.EventEmitter<PdfStatus>();

/** test hooks */
export const pdfTest = {
  get status(): PdfStatus | undefined { return lastStatus; },
  onStatus: statusEmitter.event,
  get panel(): vscode.WebviewPanel | undefined { return panel; },
  openExternal: (uri: vscode.Uri): Thenable<boolean> => vscode.env.openExternal(uri),
};

export function pdfPath(deps: Deps, key: string): string {
  return path.join(deps.config().pdfDir, `${key}.pdf`);
}

export async function openPdf(key: string, page?: number | null, quote?: string | null): Promise<boolean> {
  const deps = depsRef, ctx = ctxRef;
  if (!deps || !ctx || !KEY_RE.test(key || "")) return false;
  const mode = deps.config().pdfViewer;
  const file = pdfPath(deps, key);
  const exists = fs.existsSync(file);
  if (mode === "browser" || !exists) {
    if (!exists && mode !== "browser") deps.output.appendLine(`[pdf] ${file} not found locally, opening via the server`);
    if (!deps.api.ready) {
      void vscode.window.showWarningMessage(`citeditor: no local PDF for ${key} and the server is not running.`);
      return false;
    }
    const url = `${deps.api.baseUrl}/pdf/${encodeURIComponent(key)}.pdf${page ? `#page=${page}` : ""}`;
    return pdfTest.openExternal(vscode.Uri.parse(url));
  }
  const uri = vscode.Uri.file(file);
  if (mode === "latex-workshop") {
    try {
      await vscode.commands.executeCommand("vscode.openWith", uri, "latex-workshop-pdf-hook", vscode.ViewColumn.Beside);
      return true;
    } catch (e) {
      deps.output.appendLine(`[pdf] LaTeX Workshop viewer not available (${e}); using the built-in viewer`);
    }
  }
  const media = vscode.Uri.joinPath(ctx.extensionUri, "media");
  if (!panel) {
    ready = false;
    panel = vscode.window.createWebviewPanel("citeditor.pdf", key, { viewColumn: vscode.ViewColumn.Beside, preserveFocus: true },
      { enableScripts: true, retainContextWhenHidden: true, localResourceRoots: [media] });
    panel.iconPath = vscode.Uri.joinPath(media, "icon.svg");
    panel.onDidDispose(() => { panel = undefined; ready = false; pending = undefined; });
    panel.webview.onDidReceiveMessage((m: { type: string } & Partial<PdfStatus> & { message?: string }) => {
      if (m.type === "ready") {
        ready = true;
        if (pending) { void panel?.webview.postMessage(pending); pending = undefined; }
      } else if (m.type === "status") {
        lastStatus = { key: m.key!, page: m.page!, numPages: m.numPages!, highlights: m.highlights!, error: m.error };
        statusEmitter.fire(lastStatus);
      } else if (m.type === "log") deps.output.appendLine(`[pdf] ${m.message}`);
    });
    panel.webview.html = html(panel.webview, media);
  } else panel.reveal(vscode.ViewColumn.Beside, true);
  panel.title = `${key}${page ? ` · p. ${page}` : ""}`;
  const data = new Uint8Array(fs.readFileSync(file));
  const msg = { type: "open", key, page: page || 1, quote: quote || "", data };
  if (ready) void panel.webview.postMessage(msg);
  else pending = msg;
  return true;
}

function html(webview: vscode.Webview, media: vscode.Uri): string {
  const nonce = Array.from({ length: 32 }, () => Math.floor(Math.random() * 36).toString(36)).join("");
  const u = (p: string) => webview.asWebviewUri(vscode.Uri.joinPath(media, p));
  // pdf.js and its worker are fetched and started from blob: URLs (webviews refuse cross-origin module scripts/workers)
  const csp = `default-src 'none'; img-src ${webview.cspSource} blob: data:; style-src ${webview.cspSource} 'unsafe-inline'; `
    + `font-src ${webview.cspSource} data:; connect-src ${webview.cspSource}; script-src 'nonce-${nonce}' blob:; worker-src blob:;`;
  return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="${u("pdfjs/pdf_viewer.css")}"><link rel="stylesheet" href="${u("pdfviewer/viewer.css")}">
</head><body data-pdfjs="${u("pdfjs")}">
<div id="bar"><span id="title"></span><span id="pageinfo"></span>
  <button id="prev" title="Previous page">‹</button><button id="next" title="Next page">›</button>
  <button id="zoomOut" title="Zoom out">−</button><button id="zoomIn" title="Zoom in">+</button><button id="fit" title="Fit width">Fit</button>
  <button id="hlNext" title="Jump to the quote">Quote</button></div>
<div id="msg"></div><div id="pages"></div>
<script nonce="${nonce}" src="${u("pdfviewer/viewer.js")}"></script>
</body></html>`;
}

export function register(ctx: vscode.ExtensionContext, deps: Deps): void {
  ctxRef = ctx;
  depsRef = deps;
  ctx.subscriptions.push(
    vscode.commands.registerCommand("citeditor.openPdf", (key: string, page?: number | null, quote?: string | null) =>
      openPdf(key, page, quote)),
    // test hook (like citeditor._sidebar): tests run their own copy of this module, so they get the live one here
    vscode.commands.registerCommand("citeditor._pdf", () => pdfTest),
    { dispose: () => panel?.dispose() },
  );
}
