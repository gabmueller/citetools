/**
 * Records every text document change (see ./changeLog.ts) so features can move a remembered offset to the current
 * document version: a code-action "at cursor" offset, the sidebar's selection end, a search QuickPick's cursor.
 */
import * as vscode from "vscode";
import { ChangeLog } from "./changeLog";

const log = new ChangeLog();

export function registerDocChanges(ctx: vscode.ExtensionContext): void {
  ctx.subscriptions.push(
    vscode.workspace.onDidChangeTextDocument((e) => log.record(e.document.uri.toString(), e.document.version, e.contentChanges)),
    vscode.workspace.onDidCloseTextDocument((d) => log.forget(d.uri.toString())),
  );
}

/** A document position remembered as (UTF-16 offset, document version). */
export interface DocMark {
  offset: number;
  version: number;
}

export function markAt(doc: vscode.TextDocument, pos: vscode.Position): DocMark {
  return { offset: doc.offsetAt(pos), version: doc.version };
}

/** The mark's UTF-16 offset in the document as it is now, or undefined when the text around it was replaced. */
export function currentOffset(doc: vscode.TextDocument, m: DocMark): number | undefined {
  return log.map(doc.uri.toString(), m.offset, m.version, doc.version);
}
