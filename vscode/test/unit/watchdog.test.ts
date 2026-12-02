import * as assert from "assert";
import { spawn } from "child_process";
import { startWatchdog } from "../../src/watchdog";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const alive = (pid: number) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};
async function until(f: () => boolean, ms: number): Promise<boolean> {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (f()) return true;
    await sleep(100);
  }
  return f();
}

suite("watchdog (server outlives a crashed extension host)", () => {
  test("kills the server's whole process group once the parent dies", async function () {
    this.timeout(15000);
    // stand-in for uv + its python child: a detached group leader with a grandchild that ignores SIGTERM
    const server = spawn("/bin/sh", ["-c", "trap '' TERM; sleep 60 & wait"], { detached: true, stdio: "ignore" });
    const parent = spawn("sleep", ["60"], { stdio: "ignore" }); // stand-in for the extension host
    await sleep(300);
    const wd = startWatchdog(parent.pid!, server.pid!)!;
    assert.ok(wd.pid && alive(wd.pid));
    await sleep(1500);
    assert.ok(alive(server.pid!), "server untouched while the parent lives");
    parent.kill("SIGKILL");
    const groupGone = () => { try { process.kill(-server.pid!, 0); return false; } catch { return true; } };
    assert.ok(await until(groupGone, 8000), "server group killed after the parent died (SIGTERM ignored -> SIGKILL)");
    assert.ok(await until(() => !alive(wd.pid!), 3000), "watchdog exited");
  });

  test("exits by itself when the server group is stopped normally", async function () {
    this.timeout(10000);
    const server = spawn("sleep", ["60"], { detached: true, stdio: "ignore" });
    await sleep(200);
    const wd = startWatchdog(process.pid, server.pid!)!;
    await sleep(500);
    process.kill(-server.pid!, "SIGKILL");
    assert.ok(await until(() => !alive(wd.pid!), 4000), "watchdog gone after the server group");
  });
});
