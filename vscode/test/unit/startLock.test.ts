import * as assert from "assert";
import { spawn } from "child_process";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { acquireStartLock } from "../../src/startLock";

const tmp = () => path.join(fs.mkdtempSync(path.join(os.tmpdir(), "citeditor-lock-")), "db.sqlite.start.lock");
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

suite("startLock (two windows starting on the same database)", () => {
  test("a second start waits until the first released the lock", async () => {
    const f = tmp();
    const a = await acquireStartLock(f, { staleMs: 60000, timeoutMs: 5000 });
    // a lock held by another live process (stand-in for a second window's extension host)
    const other = spawn("sleep", ["30"], { stdio: "ignore" });
    a.release();
    fs.writeFileSync(f, `${other.pid} ${Date.now()} x`);
    let waited = false;
    const t0 = Date.now();
    const pb = acquireStartLock(f, { staleMs: 60000, timeoutMs: 5000, onWait: () => { waited = true; } });
    await sleep(700);
    assert.ok(waited, "second start waits");
    fs.unlinkSync(f); // the other window's server is up: lock released
    const b = await pb;
    assert.ok(Date.now() - t0 >= 600);
    assert.ok(fs.existsSync(f));
    b.release();
    assert.ok(!fs.existsSync(f));
    other.kill();
  });

  test("a lock of a dead process or an old lock is taken over", async () => {
    const f = tmp();
    const dead = spawn("true");
    await new Promise((r) => dead.on("exit", r));
    fs.writeFileSync(f, `${dead.pid} ${Date.now()} x`);
    const a = await acquireStartLock(f, { staleMs: 60000, timeoutMs: 2000 });
    assert.ok(a.waited < 1000);
    a.release();
    const live = spawn("sleep", ["30"], { stdio: "ignore" });
    fs.writeFileSync(f, `${live.pid} ${Date.now() - 120000} x`);
    const b = await acquireStartLock(f, { staleMs: 60000, timeoutMs: 2000 });
    b.release();
    live.kill();
  });

  test("times out with a clear message while another live start holds it", async () => {
    const f = tmp();
    const live = spawn("sleep", ["30"], { stdio: "ignore" });
    fs.writeFileSync(f, `${live.pid} ${Date.now()} x`);
    await assert.rejects(acquireStartLock(f, { staleMs: 60000, timeoutMs: 600 }), /still starting on the same database/);
    live.kill();
  });

  test("release does not remove a lock that was taken over by a newer start", async () => {
    const f = tmp();
    const a = await acquireStartLock(f, { staleMs: 60000, timeoutMs: 2000 });
    fs.writeFileSync(f, "999999 1 newer"); // taken over (e.g. a restart in the same process after a stop)
    a.release();
    assert.strictEqual(fs.readFileSync(f, "utf8"), "999999 1 newer");
  });
});
