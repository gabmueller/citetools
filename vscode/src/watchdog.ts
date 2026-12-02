/**
 * Server watchdog: the server runs in its own process group (detached) so stop() can signal uv and python together;
 * that also means nothing kills it when the extension host dies without running deactivate() (crash, OOM kill,
 * SIGKILL of the remote extension host). The watchdog is a tiny /bin/sh loop, also detached, that checks every
 * second whether the extension host is still alive; when it is gone it sends SIGTERM to the server's process group,
 * then SIGKILL after 3 s. It exits by itself as soon as the server group is gone (normal stop()).
 *
 * No VS Code imports (unit-tested in node: test/unit/watchdog.test.ts). POSIX only (macOS, Linux remotes).
 */
import { ChildProcess, spawn } from "child_process";

export const WATCHDOG_SCRIPT = [
  'parent="$1"; group="$2"',
  'while kill -0 "$parent" 2>/dev/null; do',
  '  kill -0 -- "-$group" 2>/dev/null || exit 0',
  "  sleep 1",
  "done",
  'kill -TERM -- "-$group" 2>/dev/null',
  "i=0",
  'while [ $i -lt 30 ] && kill -0 -- "-$group" 2>/dev/null; do sleep 0.1; i=$((i+1)); done',
  'kill -KILL -- "-$group" 2>/dev/null',
  "exit 0",
].join("\n");

/** Start a watchdog that kills process group `group` once process `parent` is gone. Undefined on Windows. */
export function startWatchdog(parent: number, group: number): ChildProcess | undefined {
  if (process.platform === "win32") return undefined;
  const p = spawn("/bin/sh", ["-c", WATCHDOG_SCRIPT, "citeditor-watchdog", String(parent), String(group)], {
    detached: true,
    stdio: "ignore",
  });
  p.on("error", () => undefined);
  p.unref();
  return p;
}
