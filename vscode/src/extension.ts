/**
 * Activation wiring: output channel, server child process, shared state, version poller, core commands,
 * then the four feature modules (each registers its own providers/commands).
 */
import * as vscode from "vscode";
import { ApiClient } from "./api";
import { readConfig } from "./config";
import { Deps, RegisterFn } from "./deps";
import { registerDocChanges } from "./docChanges";
import * as bibSearch from "./features/bibSearch";
import * as editorMarks from "./features/editorMarks";
import * as hoverDiagnostics from "./features/hoverDiagnostics";
import * as pdfViewer from "./features/pdfViewer";
import * as sidebar from "./features/sidebar";
import { ServerManager, StartCancelled } from "./server";
import { CiteditorState } from "./state";

/** What activate() returns (vscode.extensions.getExtension("local.citeditor-vscode").exports) — used by tests. */
export interface CiteditorExports extends Deps {
  /** resolves when the first server start finished (rejects if it failed) */
  ready: Promise<void>;
}

let server: ServerManager | undefined;

const RESTART_KEYS = ["citetoolsDir", "config", "texRoot", "bib", "db", "port", "live", "uvPath", "uvArgs", "env"];

export function activate(ctx: vscode.ExtensionContext): CiteditorExports {
  const output = vscode.window.createOutputChannel("citeditor");
  const api = new ApiClient();
  const state = new CiteditorState();
  server = new ServerManager(api, state, output);
  const srv = server;
  ctx.subscriptions.push(output, state);
  registerDocChanges(ctx);
  const deps: Deps = { api, server: srv, state, output, config: readConfig };
  /** the server was started once in this window (by relevance or by the user); later starts are the user's */
  let started = false;

  // ---- core commands
  ctx.subscriptions.push(
    vscode.commands.registerCommand("citeditor.restartServer", async () => {
      started = true;
      try {
        await srv.restart();
        vscode.window.setStatusBarMessage("citeditor server restarted", 3000);
      } catch (e) {
        if (e instanceof StartCancelled) return; // a newer stop/restart took over
        void vscode.window.showErrorMessage(`citeditor: ${(e as Error).message}`);
      }
    }),
    vscode.commands.registerCommand("citeditor.stopServer", () => srv.stop()),
    vscode.commands.registerCommand("citeditor.showOutput", () => output.show(true)),
    vscode.commands.registerCommand("citeditor.reimport", async () => {
      try {
        const r = await api.reimport();
        vscode.window.setStatusBarMessage(`citeditor import: ${r.inserted} new, ${r.updated} refreshed`, 5000);
        const st = await api.state();
        state.setVersion(st.version);
        return r;
      } catch (e) {
        void vscode.window.showErrorMessage(`citeditor import failed: ${(e as Error).message}`);
        return undefined;
      }
    }),
  );

  // ---- status bar
  const status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  status.command = "citeditor.showOutput";
  const paint = () => {
    const s = state.serverStatus;
    status.text = s === "ready" ? "$(quote) citeditor" : s === "starting" ? "$(sync~spin) citeditor"
      : s === "error" ? "$(error) citeditor" : "$(circle-slash) citeditor";
    status.tooltip = s === "ready" ? `citeditor server on ${api.baseUrl}` : `citeditor server: ${s}`;
    status.show();
  };
  paint();
  ctx.subscriptions.push(status, state.onDidChangeServer(paint));

  // ---- version poller: fires state.onDidChangeVersion when the server's data changed
  let pollTimer: NodeJS.Timeout | undefined;
  let polling = false;
  const schedulePoll = () => {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      if (polling || state.serverStatus !== "ready") return;
      polling = true;
      try {
        state.setVersion((await api.state()).version);
      } catch {
        /* server exit is reported by ServerManager */
      } finally {
        polling = false;
      }
    }, Math.max(500, readConfig().pollInterval));
  };
  schedulePoll();
  ctx.subscriptions.push({ dispose: () => pollTimer && clearInterval(pollTimer) });

  // ---- settings changes
  ctx.subscriptions.push(vscode.workspace.onDidChangeConfiguration((e) => {
    if (e.affectsConfiguration("citeditor.pollInterval")) schedulePoll();
    if (RESTART_KEYS.some((k) => e.affectsConfiguration(`citeditor.${k}`)) && state.serverStatus !== "stopped")
      void vscode.commands.executeCommand("citeditor.restartServer");
  }));

  // ---- features (one failing must not take the others down)
  const features: [string, RegisterFn][] = [
    ["editorMarks", editorMarks.register],
    ["sidebar", sidebar.register],
    ["hoverDiagnostics", hoverDiagnostics.register],
    ["bibSearch", bibSearch.register],
    ["pdfViewer", pdfViewer.register],
  ];
  for (const [name, reg] of features) {
    try {
      const r = reg(ctx, deps);
      if (r instanceof Promise) r.catch((e) => output.appendLine(`[citeditor] feature ${name} failed: ${e}`));
    } catch (e) {
      output.appendLine(`[citeditor] feature ${name} failed to register: ${(e as Error).stack ?? e}`);
    }
  }

  // ---- start the server (in the background; activation returns at once) — only in a window that works on the
  // thesis: activation also happens for any other LaTeX workspace, which must not get a thesis server/diagnostics
  const startNow = (): Promise<void> => {
    started = true;
    const p = srv.start();
    p.catch((e) => {
      if (e instanceof StartCancelled) return;
      void vscode.window.showErrorMessage(`citeditor server failed to start: ${(e as Error).message}`,
        "Show log", "Retry").then((a) => {
        if (a === "Show log") output.show(true);
        if (a === "Retry") void vscode.commands.executeCommand("citeditor.restartServer");
      });
    });
    return p;
  };
  const startIfRelevant = () => {
    if (!started && state.serverStatus === "stopped" && srv.relevant()) void startNow();
  };
  let ready: Promise<void>;
  if (srv.relevant()) ready = startNow();
  else {
    const c = readConfig();
    output.appendLine(c.texRoot
      ? `[citeditor] idle: this window does not work on the thesis (texRoot ${c.texRoot}, config `
        + `${c.configFile || "none"}); the server starts when a thesis file is opened or via 'citeditor: Restart Server'.`
      : "[citeditor] idle: no thesis configured. Point citeditor.config at your citetools.toml (or set "
        + "CITETOOLS_CONFIG, or put citetools.toml in the workspace folder), or set citeditor.texRoot and citeditor.bib.");
    ready = Promise.resolve();
  }
  ctx.subscriptions.push(
    vscode.workspace.onDidOpenTextDocument(startIfRelevant),
    vscode.workspace.onDidChangeWorkspaceFolders(startIfRelevant),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (RESTART_KEYS.some((k) => e.affectsConfiguration(`citeditor.${k}`))) startIfRelevant();
    }),
  );

  return { ...deps, ready };
}

export async function deactivate(): Promise<void> {
  await server?.stop();
  server = undefined;
}
