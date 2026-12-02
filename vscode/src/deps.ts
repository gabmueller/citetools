import * as vscode from "vscode";
import type { ApiClient } from "./api";
import type { CiteditorConfig } from "./config";
import type { ServerManager } from "./server";
import type { CiteditorState } from "./state";

/** What every feature module's register(ctx, deps) gets. */
export interface Deps {
  /** JSON client; baseUrl is "" while the server is down (calls then throw). Same object across restarts. */
  api: ApiClient;
  /** child-process manager: server.fileFor(doc) maps a document to its server file name ("02.tex") */
  server: ServerManager;
  /** shared state + event bus (current sentence, per-document analysis, version/server events) */
  state: CiteditorState;
  /** the "citeditor" output channel (server log; features may append lines prefixed with [feature]) */
  output: vscode.OutputChannel;
  /** current settings (re-read on each call) */
  config: () => CiteditorConfig;
}

/** Signature every feature module exports. */
export type RegisterFn = (ctx: vscode.ExtensionContext, deps: Deps) => void | Promise<void>;

/** Register a command that only reports "not implemented yet" (stubs; feature agents replace these). */
export function stubCommand(ctx: vscode.ExtensionContext, id: string, feature: string): void {
  ctx.subscriptions.push(vscode.commands.registerCommand(id, () =>
    vscode.window.showInformationMessage(`citeditor: ${id} is not implemented yet (feature ${feature}).`)));
}
