/**
 * Smoke: activation on a .tex file starts the server against the fixture copy, /api/state answers, the
 * "citeditor" output channel exists and has the server log, stop/restart work, and (checked by runTest.ts after
 * VS Code exits) deactivation stops the process.
 */
import * as assert from "assert";
import * as fs from "fs";
import * as vscode from "vscode";
import type { CiteditorExports } from "../../../src/extension";
import { activate, alive, CHAPTERS, EXT_ID, openChapter, recordPid, waitFor, WORKSPACE } from "../helpers";

suite("smoke", () => {
  let x: CiteditorExports;

  suiteSetup(async () => {
    assert.ok(WORKSPACE && fs.existsSync(CHAPTERS), "fixture workspace missing");
  });

  test("opening a .tex file activates the extension (latex language)", async () => {
    const ed = await openChapter("02.tex");
    assert.strictEqual(ed.document.languageId, "latex");
    await waitFor(() => vscode.extensions.getExtension(EXT_ID)?.isActive, 30000, "activation");
    x = await activate();
  });

  test("server is up on the fixture copy and /api/state answers", async () => {
    assert.strictEqual(x.state.serverStatus, "ready");
    assert.ok(x.server.pid && alive(x.server.pid), "server process alive");
    assert.match(x.api.baseUrl, /^http:\/\/127\.0\.0\.1:\d+$/);
    const st = await x.api.state();
    assert.strictEqual(typeof st.version, "number");
    assert.strictEqual(st.live.status, "off"); // fixture runs --no-live
    // raw fetch too, independent of the client
    const raw = await (await fetch(x.api.baseUrl + "/api/state")).json() as { version: number };
    assert.strictEqual(typeof raw.version, "number");
    const files = await x.api.files();
    assert.strictEqual(fs.realpathSync(files.tex_root), fs.realpathSync(CHAPTERS), "server works on the copy");
    assert.ok(files.files.some((f) => f.name === "02.tex"));
    // --import ran against the temp db: the copy has suggestions
    const d = await x.api.data("02.tex");
    assert.ok(d.suggestions.length > 0, "imported suggestions");
    assert.ok(fs.existsSync(x.config().db), "db in the fixture dir");
  });

  test("fileFor maps chapter documents only", async () => {
    const doc = vscode.window.activeTextEditor!.document;
    assert.strictEqual(x.server.fileFor(doc), "02.tex");
    const main = await vscode.workspace.openTextDocument(WORKSPACE + "/main.tex");
    assert.strictEqual(x.server.fileFor(main), undefined);
  });

  test("segment endpoint returns units with offsets inside the document", async () => {
    const doc = vscode.window.activeTextEditor!.document;
    const seg = await x.api.segment("02.tex", doc.getText());
    assert.ok(seg.units.length > 10);
    const u = seg.units[seg.units.length - 1];
    assert.ok(u.end <= doc.getText().length);
  });

  test("output channel 'citeditor' exists and carries the server log", async () => {
    assert.strictEqual(x.output.name, "citeditor");
    await vscode.commands.executeCommand("citeditor.showOutput");
    const doc = await waitFor(() => vscode.workspace.textDocuments.find(
      (d) => d.uri.scheme === "output" && /citeditor/.test(d.uri.toString()) && /ready on/.test(d.getText())),
    10000, "output document with the server log");
    assert.match(doc.getText(), /citeditor: http:\/\/127\.0\.0\.1/); // printed by the python server itself
  });

  test("stopServer stops the process, restartServer starts a new one", async () => {
    const pid = x.server.pid!;
    await vscode.commands.executeCommand("citeditor.stopServer");
    assert.strictEqual(x.state.serverStatus, "stopped");
    await waitFor(() => !alive(pid), 10000, "server process exit");
    await assert.rejects(x.api.state(), /not running/);
    await vscode.commands.executeCommand("citeditor.restartServer");
    assert.strictEqual(x.state.serverStatus, "ready");
    recordPid(x.server.pid);
    assert.ok(x.server.pid && x.server.pid !== pid && alive(x.server.pid));
    assert.strictEqual(typeof (await x.api.state()).version, "number");
  });

  test("version poller fires onDidChangeVersion when the server data changes", async () => {
    const d = await x.api.data("02.tex");
    const s = d.suggestions.find((s) => s.status === "open")!;
    const fired = new Promise<number>((r) => {
      const sub = x.state.onDidChangeVersion((v) => { sub.dispose(); r(v); });
    });
    await x.api.setStatus(s.id, "skipped");
    const v = await Promise.race([fired, new Promise<number>((_, rej) => setTimeout(() => rej(new Error("no event")), 8000))]);
    assert.strictEqual(typeof v, "number");
    await x.api.setStatus(s.id, "open");
  });
});
