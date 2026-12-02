/** Helpers for integration tests (run inside the VS Code extension host). */
import * as assert from "assert";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import type { CiteditorExports } from "../../src/extension";

export const EXT_ID = "local.citeditor-vscode";
export const WORKSPACE = process.env.CITEDITOR_TEST_WORKSPACE || "";
export const CHAPTERS = path.join(WORKSPACE, "chapters");

/** Record a server pid; runTest.ts asserts after VS Code exits that it is gone (deactivate stopped it). */
export function recordPid(pid: number | undefined): void {
  if (pid && process.env.CITEDITOR_TEST_PIDFILE) fs.appendFileSync(process.env.CITEDITOR_TEST_PIDFILE, `${pid}\n`);
}

/** Activate the extension, wait for the server, record its pid. */
export async function activate(): Promise<CiteditorExports> {
  const ext = vscode.extensions.getExtension<CiteditorExports>(EXT_ID);
  assert.ok(ext, `extension ${EXT_ID} not found`);
  const api = await ext.activate();
  await api.ready;
  recordPid(api.server.pid);
  return api;
}

/** Open a chapter copy of the fixture in an editor. */
export async function openChapter(name: string): Promise<vscode.TextEditor> {
  const doc = await vscode.workspace.openTextDocument(path.join(CHAPTERS, name));
  return vscode.window.showTextDocument(doc);
}

export const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Poll `fn` until it returns a truthy value (or throw after `timeout` ms). */
type Falsy = undefined | null | false | 0 | "";
export async function waitFor<T>(fn: () => T | Falsy | Promise<T | Falsy>, timeout = 15000, what = "condition"): Promise<T> {
  const end = Date.now() + timeout;
  let last: unknown;
  while (Date.now() < end) {
    try {
      const v = await fn();
      if (v) return v as T;
    } catch (e) {
      last = e;
    }
    await sleep(100);
  }
  throw new Error(`timed out waiting for ${what}${last ? `: ${last}` : ""}`);
}

export function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}
