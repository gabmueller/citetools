/**
 * Regression (review): the extension activates for every LaTeX workspace (onLanguage:latex). In a workspace that is
 * not the thesis it must stay idle: no server (no --import into the database, no live retrieval) and no
 * "not in any thesis bib file" warnings or thesis-key quick fixes on an unrelated paper. Opening a thesis file
 * starts it. Workspace (test/fixture/build.ts buildUnrelatedFixture): paper/ with paper.tex is the workspace folder;
 * the synthetic thesis (what citeditor.config points at) is a sibling folder outside it.
 */
import * as assert from "assert";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import type { CiteditorExports } from "../../../src/extension";
import { recordPid, sleep, waitFor, EXT_ID, WORKSPACE } from "../helpers";

suite("unrelated LaTeX workspace", function () {
  this.timeout(180000);
  let x: CiteditorExports;
  let paper: vscode.TextDocument;

  test("opening an unrelated paper.tex: extension active but idle, no server, no warnings, no hover", async () => {
    paper = await vscode.workspace.openTextDocument(path.join(WORKSPACE, "paper.tex"));
    await vscode.window.showTextDocument(paper);
    await waitFor(() => vscode.extensions.getExtension(EXT_ID)?.isActive, 30000, "activation");
    x = vscode.extensions.getExtension<CiteditorExports>(EXT_ID)!.exports;
    await x.ready;
    await sleep(4000);
    assert.strictEqual(x.state.serverStatus, "stopped");
    assert.strictEqual(x.server.pid, undefined, "no server process");
    assert.ok(!fs.existsSync(x.config().db), "database not created (no --import ran)");
    const diags = vscode.languages.getDiagnostics(paper.uri).filter((d) => d.source === "citeditor");
    assert.strictEqual(diags.length, 0, diags.map((d) => d.message).join(" | "));
    const pos = paper.positionAt(paper.getText().indexOf("someone1850") + 2);
    const hovers = (await vscode.commands.executeCommand<vscode.Hover[]>("vscode.executeHoverProvider", paper.uri, pos)) ?? [];
    const text = hovers.flatMap((h) => h.contents.map((c) => (typeof c === "string" ? c : (c as vscode.MarkdownString).value)));
    assert.ok(!text.some((t) => /references\.bib|thesis bib|citeditor/i.test(t)), `citeditor hover: ${text.join(" | ")}`);
  });

  test("opening a thesis chapter starts the server; the unrelated paper still gets no thesis warnings", async () => {
    const chapter = path.join(x.config().texRoot, "02.tex");
    const doc = await vscode.workspace.openTextDocument(chapter);
    await vscode.window.showTextDocument(doc);
    await waitFor(() => x.state.serverStatus === "ready", 120000, "server started for the thesis file");
    recordPid(x.server.pid);
    await vscode.commands.executeCommand("citeditor.refreshDiagnostics");
    await sleep(3000);
    const diags = vscode.languages.getDiagnostics(paper.uri).filter((d) => d.source === "citeditor");
    assert.strictEqual(diags.length, 0, `warnings on a file outside the thesis: ${diags.map((d) => d.message).join(" | ")}`);
  });
});
