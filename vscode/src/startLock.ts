/**
 * Start lock per database: two VS Code windows restored at the same time each start a server with --import on the
 * same SQLite file, and two concurrent imports can crash one of them (UNIQUE constraint in the importer). The lock
 * file `<db>.start.lock` (O_EXCL, holds "<pid> <ms> <token>") serialises the start phase (spawn .. first /api/state answer);
 * running servers share the database fine afterwards.
 *
 * A lock whose owner process is gone, or that is older than `staleMs`, is taken over. No VS Code imports
 * (unit-tested in node: test/unit/startLock.test.ts).
 */
import * as fs from "fs";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return (e as NodeJS.ErrnoException).code === "EPERM";
  }
}

export interface StartLock {
  release(): void;
  /** ms spent waiting for another window's start */
  waited: number;
}

export async function acquireStartLock(file: string, opts: { staleMs: number; timeoutMs: number;
  cancelled?: () => boolean; onWait?: (owner: string) => void }): Promise<StartLock> {
  const t0 = Date.now();
  let told = false;
  for (;;) {
    try {
      const fd = fs.openSync(file, "wx");
      const token = `${process.pid} ${Date.now()} ${Math.random().toString(36).slice(2)}`;
      fs.writeSync(fd, token);
      fs.closeSync(fd);
      let released = false;
      return {
        waited: Date.now() - t0,
        release: () => {
          if (released) return;
          released = true;
          try {
            if (fs.readFileSync(file, "utf8") === token) fs.unlinkSync(file); // still ours (not taken over)
          } catch {
            /* gone */
          }
        },
      };
    } catch (e) {
      if ((e as NodeJS.ErrnoException).code !== "EEXIST") throw e;
    }
    let owner = "";
    try {
      owner = fs.readFileSync(file, "utf8");
    } catch {
      continue; // released meanwhile
    }
    if (!owner) {
      // just created, not written yet (between open and write of the other start)
      let age = 0;
      try {
        age = Date.now() - fs.statSync(file).mtimeMs;
      } catch {
        continue;
      }
      if (age < 2000) {
        await sleep(50);
        continue;
      }
    }
    const [pid, ms] = owner.split(" ").map(Number);
    const stale = !pid || pid === process.pid || !alive(pid) || !ms || Date.now() - ms > opts.staleMs;
    if (stale) {
      try {
        fs.unlinkSync(file);
      } catch {
        /* someone else took it over */
      }
      continue;
    }
    if (!told) {
      told = true;
      opts.onWait?.(owner);
    }
    if (opts.cancelled?.()) throw new Error("cancelled");
    if (Date.now() - t0 > opts.timeoutMs) throw new Error(`another citeditor server is still starting on the same database (lock ${file}, pid ${pid})`);
    await sleep(250);
  }
}
