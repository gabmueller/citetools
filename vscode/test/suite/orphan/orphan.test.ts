/**
 * Regression (review): the server runs in its own process group, so it used to outlive an extension host that died
 * without deactivate() (crash, OOM kill, SIGKILL of a remote extension host). The test records the server group
 * (uv + python), writes the crash marker and SIGKILLs its own extension host; test/runTest.ts then checks that every
 * recorded pid is gone (the watchdog killed them). workspace.json: expectHostCrash.
 */
import * as assert from "assert";
import { execFileSync } from "child_process";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import { activate, alive, openChapter, recordPid, sleep, waitFor, EXT_ID, WORKSPACE } from "../helpers";

suite("orphan: server dies with a killed extension host", () => {
  test("extension host is SIGKILLed while the server runs", async () => {
    await openChapter("02.tex");
    await waitFor(() => vscode.extensions.getExtension(EXT_ID)?.isActive, 30000, "activation");
    const x = await activate();
    const pid = x.server.pid!;
    assert.ok(alive(pid));
    // the python grandchild(ren) of uv: the rest of the server's process group
    await waitFor(() => execFileSync("pgrep", ["-g", String(pid)]).toString().split(/\s+/).filter(Boolean).length > 1,
      10000, "python child");
    const grp = execFileSync("pgrep", ["-g", String(pid)]).toString().split(/\s+/).filter(Boolean).map(Number);
    for (const p of grp) if (p !== pid) recordPid(p);
    console.log(`orphan: server group ${pid}: ${grp.join(",")}, watchdog ${x.server.watchdogPid}`);
    fs.writeFileSync(path.join(WORKSPACE, "host-crash.marker"), String(process.pid));
    await sleep(300);
    process.kill(process.pid, "SIGKILL");
  });
});
