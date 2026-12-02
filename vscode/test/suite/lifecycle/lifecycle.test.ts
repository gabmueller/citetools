/**
 * Server start failures and process safety (regression tests from the review):
 *  - uv missing / python error at start: one clear error message, quickly (no "stopped unexpectedly" on top)
 *  - configured port already served by another program: never "ready" against it, the error names the port
 *  - watchdog: a watchdog process watches the extension host and the server group (the crash itself is the
 *    "orphan" suite); it goes away with the server on stop
 *  - start lock: a start waits while another window's server is starting on the same database
 * Each test changes a citeditor.* workspace setting (-> citeditor.restartServer) or restarts directly.
 */
import * as assert from "assert";
import { execFileSync, spawn } from "child_process";
import * as fs from "fs";
import * as http from "http";
import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";
import type { CiteditorExports } from "../../../src/extension";
import { activate, alive, openChapter, recordPid, sleep, waitFor, EXT_ID } from "../helpers";

const errors: string[] = [];
const statuses: string[] = [];
let x: CiteditorExports;

async function setCfg(key: string, value: unknown) {
  await vscode.workspace.getConfiguration("citeditor").update(key, value, vscode.ConfigurationTarget.Workspace);
}

/** wait until the status settles on error/ready after a setting change */
async function settle(ms: number) {
  const end = Date.now() + ms;
  await sleep(300);
  while (Date.now() < end) {
    if (x.state.serverStatus === "error" || x.state.serverStatus === "ready") {
      await sleep(1500); // late second notifications would arrive now
      return;
    }
    await sleep(100);
  }
}

suite("lifecycle: start failures, foreign port, watchdog, start lock", function () {
  this.timeout(180000);

  suiteSetup(async () => {
    await openChapter("02.tex");
    await waitFor(() => vscode.extensions.getExtension(EXT_ID)?.isActive, 30000, "activation");
    x = await activate();
    const w = vscode.window as unknown as Record<string, unknown>;
    const orig = w.showErrorMessage as (...a: unknown[]) => Thenable<unknown>;
    w.showErrorMessage = (msg: string, ...rest: unknown[]) => {
      errors.push(msg);
      return orig(msg, ...rest);
    };
    x.state.onDidChangeServer((s) => {
      statuses.push(s);
      recordPid(x.server.pid);
    });
  });

  setup(() => {
    errors.length = 0;
    statuses.length = 0;
  });

  test("uv missing: one clear error, quickly", async () => {
    const t0 = Date.now();
    await setCfg("uvPath", "/nonexistent/bin/uv");
    await settle(20000);
    assert.strictEqual(x.state.serverStatus, "error");
    assert.ok(Date.now() - t0 < 15000, `took ${Date.now() - t0} ms`);
    assert.ok(errors.some((e) => /ENOENT|uv/.test(e)), `message names uv / ENOENT: ${JSON.stringify(errors)}`);
    assert.ok(!errors.some((e) => /stopped unexpectedly/.test(e)), `no 'stopped unexpectedly': ${JSON.stringify(errors)}`);
    await setCfg("uvPath", undefined);
    await waitFor(() => x.state.serverStatus === "ready", 90000, "ready again");
  });

  test("python error at start: exactly one error message, no 'stopped unexpectedly'", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "citeditor-broken-"));
    // a citetools layout (<dir>/citeditor/citeditor/) whose package fails on import
    const pkg = path.join(dir, "citeditor", "citeditor");
    fs.mkdirSync(pkg, { recursive: true });
    fs.writeFileSync(path.join(pkg, "server.py"), "");
    fs.writeFileSync(path.join(pkg, "__init__.py"), "");
    fs.writeFileSync(path.join(pkg, "__main__.py"), "raise ImportError('broken on purpose')\n");
    await setCfg("citetoolsDir", dir);
    await settle(60000);
    assert.strictEqual(x.state.serverStatus, "error");
    assert.deepStrictEqual(errors.length, 1, `one notification: ${JSON.stringify(errors)}`);
    assert.match(errors[0], /server exited during start/);
    await setCfg("citetoolsDir", undefined);
    await waitFor(() => x.state.serverStatus === "ready", 90000, "ready again");
    fs.rmSync(dir, { recursive: true, force: true });
  });

  test("configured port already in use: never 'ready' against the other server, the error names the port", async () => {
    // stand-in for the web UI's server (./run.sh, port 8765) or another window's server on the same port
    const foreign = http.createServer((req, res) => {
      res.setHeader("Content-Type", "application/json");
      if (req.url?.startsWith("/api/state")) res.end(JSON.stringify({ version: 42, live: { status: "off" } }));
      else {
        res.statusCode = 404;
        res.end("{}");
      }
    });
    await new Promise<void>((r) => foreign.listen(0, "127.0.0.1", () => r()));
    const port = (foreign.address() as { port: number }).port;
    const readyUrls: string[] = [];
    const sub = x.state.onDidChangeServer((s) => {
      if (s === "ready") readyUrls.push(x.api.baseUrl);
    });
    try {
      await setCfg("port", port);
      await settle(20000);
      assert.strictEqual(x.state.serverStatus, "error");
      assert.ok(!readyUrls.includes(`http://127.0.0.1:${port}`), `reported "ready" against the foreign server on ${port}`);
      assert.strictEqual(errors.length, 1, JSON.stringify(errors));
      assert.match(errors[0], new RegExp(`port ${port}.*already in use`));
    } finally {
      sub.dispose();
      foreign.close();
      await setCfg("port", undefined);
    }
    await waitFor(() => x.state.serverStatus === "ready", 90000, "ready again");
  });

  test("a watchdog watches the extension host and the server group; it goes away with the server", async () => {
    await waitFor(() => x.state.serverStatus === "ready", 90000, "ready");
    const pid = x.server.pid!;
    const wd = x.server.watchdogPid!;
    assert.ok(wd && alive(wd), "watchdog running");
    const args = execFileSync("ps", ["-o", "args=", "-p", String(wd)]).toString();
    assert.match(args, new RegExp(`citeditor-watchdog ${process.pid} ${pid}\\b`), `watchdog args: ${args}`);
    await vscode.commands.executeCommand("citeditor.stopServer");
    await waitFor(() => !alive(wd), 5000, "watchdog gone after stop");
    await vscode.commands.executeCommand("citeditor.restartServer");
    await waitFor(() => x.state.serverStatus === "ready", 90000, "ready again");
    recordPid(x.server.pid);
  });

  test("start lock: a start waits while another server is starting on the same database", async () => {
    const lock = `${x.server.config!.db}.start.lock`;
    assert.ok(!fs.existsSync(lock), "no lock left behind by the running server");
    const other = spawn("sleep", ["120"], { stdio: "ignore" }); // another window's extension host
    fs.writeFileSync(lock, `${other.pid} ${Date.now()} other-window`);
    try {
      const restarted = vscode.commands.executeCommand("citeditor.restartServer");
      await sleep(3000);
      assert.strictEqual(x.state.serverStatus, "starting", "still waiting for the other start");
      assert.strictEqual(x.server.pid, undefined, "no server spawned while the other one imports");
      fs.unlinkSync(lock); // the other window's server is up
      await restarted;
      await waitFor(() => x.state.serverStatus === "ready", 90000, "ready after the lock was released");
      recordPid(x.server.pid);
      assert.ok(!fs.existsSync(lock), "own lock released once ready");
    } finally {
      other.kill();
      fs.rmSync(lock, { force: true });
    }
  });
});
