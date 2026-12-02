/**
 * Runs the VS Code integration suites in test/suite/<name>/ (compiled to out/test/suite/<name>/index.js).
 *
 *   npm test                          all suites, one after the other
 *   npm run test:suite -- smoke       one suite (comma-separate several: smoke,sidebar)
 *   MOCHA_GREP="cite" npm run test:suite -- sidebar      only matching tests
 *
 * Per suite: a fresh fixture workspace (test/fixture/build.ts), its own user-data/extensions dirs under
 * .vscode-test/<suite>/, the citeditor server on a free port. Optional test/suite/<name>/fixture.json = extra
 * workspace settings. After the tests, every server pid a test recorded (helpers.activate) must be gone
 * (deactivate stopped it) and the suite's result file must report 0 failures.
 *
 * Two hosts (CITEDITOR_TEST_HOST=electron|web, default auto):
 *  - electron: @vscode/test-electron, desktop VS Code. Needs a GUI session (on macOS `launchctl managername`
 *    = Aqua); from a background/SSH session Electron hangs before printing anything.
 *  - web: the VS Code *server* build of the same version (node extension host = the same one desktop VS Code
 *    uses for remote workspaces) + its web workbench in headless Chromium (test/webDriver.py, python
 *    playwright via uv). The extension runs as a normal node extension (child_process, fetch, fs).
 *
 * Env: VSCODE_TEST_VERSION (default pinned below), KEEP_FIXTURE=1 keeps the temp workspace,
 *      CITEDITOR_TEST_TIMEOUT (s, web host, default 900).
 */
import { ChildProcess, execFileSync, spawn } from "child_process";
import * as fs from "fs";
import * as net from "net";
import * as path from "path";
import { runTests } from "@vscode/test-electron";
import { buildFixture, buildUnrelatedFixture, CITETOOLS_DIR, cleanEnv, Fixture } from "./fixture/build";

const ROOT = path.resolve(__dirname, "..", "..");
const CACHE = path.join(ROOT, ".vscode-test");
// pinned so parallel runs share one cached download in .vscode-test/ (no re-download when stable moves)
const VSCODE_VERSION = process.env.VSCODE_TEST_VERSION || "1.149.0";
const PLAYWRIGHT = "playwright==1.65.3"; // matches the chromium in ~/Library/Caches/ms-playwright

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.on("error", reject);
    s.listen(0, "127.0.0.1", () => {
      const a = s.address() as net.AddressInfo;
      s.close(() => resolve(a.port));
    });
  });
}

function pickHost(): "electron" | "web" {
  const h = process.env.CITEDITOR_TEST_HOST;
  if (h === "electron" || h === "web") return h;
  if (process.platform === "darwin") {
    try {
      return execFileSync("launchctl", ["managername"]).toString().trim() === "Aqua" ? "electron" : "web";
    } catch {
      return "web";
    }
  }
  if (process.platform === "linux") return process.env.DISPLAY || process.env.WAYLAND_DISPLAY ? "electron" : "web";
  return "electron";
}

// ------------------------------------------------------------------------------------------------ web host

function serverPlatform(): string {
  const arch = process.arch === "arm64" ? "arm64" : "x64";
  if (process.platform === "darwin") return arch === "arm64" ? "darwin-arm64" : "darwin";
  if (process.platform === "linux") return `linux-${arch}`;
  throw new Error(`web host not supported on ${process.platform}`);
}

/** VS Code server (web) build of VSCODE_VERSION, downloaded once into .vscode-test/. */
async function ensureServer(): Promise<string> {
  const plat = serverPlatform();
  const dir = path.join(CACHE, `vscode-server-${plat}-web-${VSCODE_VERSION}`);
  const bin = path.join(dir, "bin", "code-server");
  if (fs.existsSync(bin)) return bin;
  const lock = dir + ".downloading";
  // another parallel run is downloading: wait for it
  for (let i = 0; fs.existsSync(lock) && i < 600; i++) await sleep(1000);
  if (fs.existsSync(bin)) return bin;
  fs.mkdirSync(CACHE, { recursive: true });
  fs.writeFileSync(lock, String(process.pid));
  try {
    const url = `https://update.code.visualstudio.com/${VSCODE_VERSION}/server-${plat}-web/stable`;
    console.log(`downloading VS Code server ${VSCODE_VERSION} (${plat}) ...`);
    const r = await fetch(url);
    if (!r.ok) throw new Error(`download ${url}: HTTP ${r.status}`);
    const zip = dir + ".zip";
    fs.writeFileSync(zip, Buffer.from(await r.arrayBuffer()));
    const tmp = dir + ".tmp";
    fs.rmSync(tmp, { recursive: true, force: true });
    execFileSync("unzip", ["-q", zip, "-d", tmp]);
    const inner = fs.readdirSync(tmp).find((d) => d.startsWith("vscode-server"));
    fs.renameSync(path.join(tmp, inner!), dir);
    fs.rmSync(tmp, { recursive: true, force: true });
    fs.rmSync(zip, { force: true });
  } finally {
    fs.rmSync(lock, { force: true });
  }
  return bin;
}

function killGroup(p: ChildProcess) {
  if (!p.pid) return;
  try {
    process.kill(-p.pid, "SIGTERM");
  } catch {
    /* gone */
  }
  setTimeout(() => {
    try {
      process.kill(-p.pid!, "SIGKILL");
    } catch {
      /* gone */
    }
  }, 3000).unref();
}

/**
 * Suites whose test kills its own extension host (test/suite/<name>/workspace.json "expectHostCrash"): the test writes
 * CRASH_MARKER (in the workspace) right before SIGKILLing the extension host; the runner then stops waiting for the
 * workbench and checks the recorded server pids itself.
 */
const CRASH_MARKER = "host-crash.marker";

async function runWeb(name: string, fx: Fixture, testsPath: string, env: Record<string, string>,
  expectHostCrash = false): Promise<boolean> {
  const bin = await ensureServer();
  const base = path.join(CACHE, name);
  const port = await freePort();
  const serverLog = path.join(base, "server.log");
  fs.rmSync(path.join(base, "server-data"), { recursive: true, force: true });
  fs.rmSync(path.join(base, "user-data"), { recursive: true, force: true });
  const out = fs.openSync(serverLog, "w");
  // the remote extension host inherits this environment (that is how the tests get CITEDITOR_TEST_*)
  const srv = spawn(bin, ["--host", "127.0.0.1", "--port", String(port), "--without-connection-token",
    "--accept-server-license-terms", "--enable-smoke-test-driver", "--telemetry-level", "off",
    "--server-data-dir", path.join(base, "server-data"), "--user-data-dir", path.join(base, "user-data")],
  { env: { ...process.env, ...env }, detached: true, stdio: ["ignore", out, out] });
  try {
    for (let i = 0; ; i++) {
      try {
        if ((await fetch(`http://127.0.0.1:${port}/version`)).ok) break;
      } catch {
        /* not up */
      }
      if (i > 120 || srv.exitCode !== null) throw new Error(`VS Code server did not start (see ${serverLog})`);
      await sleep(250);
    }
    const auth = `127.0.0.1:${port}`;
    const remote = (p: string) => `vscode-remote://${auth}${p}`;
    const payload = JSON.stringify([["extensionDevelopmentPath", remote(ROOT)], ["extensionTestsPath", remote(testsPath)],
      ["skipWelcome", "true"]]);
    const url = `http://${auth}/?folder=${encodeURIComponent(fx.dir)}&payload=${encodeURIComponent(payload)}`;
    const code = await new Promise<number>((resolve) => {
      const d = spawn("uv", ["run", "--no-project", "--python", "3.12", "--with", PLAYWRIGHT, "python", "-I",
        path.join(ROOT, "test", "webDriver.py"), url, process.env.CITEDITOR_TEST_TIMEOUT || "900",
        path.join(base, "workbench.log")], { cwd: ROOT, stdio: "inherit" });
      d.on("exit", (c) => resolve(c ?? 1));
      d.on("error", () => resolve(1));
      if (expectHostCrash) {
        const marker = path.join(fx.dir, CRASH_MARKER);
        const iv = setInterval(() => {
          if (!fs.existsSync(marker)) return;
          clearInterval(iv);
          console.log(`suite ${name}: extension host was killed by the test; checking its server is gone`);
          d.kill("SIGTERM");
          resolve(0);
        }, 200);
        d.on("exit", () => clearInterval(iv));
      }
    });
    if (code !== 0) console.error(`suite ${name}: test exit code ${code} (logs: ${base}/workbench.log, ${serverLog})`);
    return code === 0;
  } finally {
    // give the extension host a moment to run deactivate() before the pid check (it exits after the tests)
    await sleep(500);
    const deadline = Date.now() + 8000;
    while (Date.now() < deadline && readPids(fx).some(alive)) await sleep(200);
    // checked before the VS Code server goes down: these were not stopped by the extension's deactivate()
    for (const pid of readPids(fx).filter(alive))
      console.error(`suite ${name}: server pid ${pid} survived the extension host shutdown (deactivate)`);
    killGroup(srv);
    fs.closeSync(out);
  }
}

// ------------------------------------------------------------------------------------------------ electron host

async function runElectron(name: string, fx: Fixture, testsPath: string, env: Record<string, string>): Promise<boolean> {
  const base = path.join(CACHE, name);
  const userData = path.join(base, "user-data");
  fs.rmSync(userData, { recursive: true, force: true });
  fs.mkdirSync(path.join(base, "extensions"), { recursive: true });
  try {
    await runTests({
      version: VSCODE_VERSION,
      cachePath: CACHE,
      extensionDevelopmentPath: ROOT,
      extensionTestsPath: testsPath,
      extensionTestsEnv: env,
      launchArgs: [fx.dir, "--user-data-dir", userData, "--extensions-dir", path.join(base, "extensions"),
        "--disable-workspace-trust", "--skip-welcome", "--skip-release-notes", "--disable-updates",
        "--no-sandbox", "--disable-gpu"],
    });
    return true;
  } catch (e) {
    console.error(`suite ${name} failed: ${(e as Error).message}`);
    return false;
  }
}

// ------------------------------------------------------------------------------------------------ main

function readPids(fx: Fixture): number[] {
  if (!fs.existsSync(fx.pidFile)) return [];
  return fs.readFileSync(fx.pidFile, "utf8").split(/\s+/).filter(Boolean).map(Number);
}

async function runSuite(name: string, host: "electron" | "web"): Promise<boolean> {
  const testsPath = path.join(ROOT, "out", "test", "suite", name, "index.js");
  if (!fs.existsSync(testsPath)) {
    console.error(`no suite ${name} (${testsPath})`);
    return false;
  }
  const extraFile = path.join(ROOT, "test", "suite", name, "fixture.json");
  const extra = fs.existsSync(extraFile) ? JSON.parse(fs.readFileSync(extraFile, "utf8")) : {};
  // workspace.json: {"kind": "thesis" | "unrelated", "expectHostCrash": boolean}
  const wsFile = path.join(ROOT, "test", "suite", name, "workspace.json");
  const ws = fs.existsSync(wsFile) ? JSON.parse(fs.readFileSync(wsFile, "utf8")) as
    { kind?: string; expectHostCrash?: boolean } : {};
  if (ws.expectHostCrash && host !== "web") {
    console.log(`\n=== suite ${name}: skipped on the ${host} host (kills its extension host; web host only)`);
    return true;
  }
  const fx = ws.kind === "unrelated" ? buildUnrelatedFixture(name, extra) : buildFixture(name, extra);
  fs.mkdirSync(path.join(CACHE, name), { recursive: true });
  const resultFile = path.join(fx.dir, "mocha-result.json");
  const env: Record<string, string> = {
    CITEDITOR_TEST_WORKSPACE: fx.dir,
    CITEDITOR_TEST_PIDFILE: fx.pidFile,
    CITEDITOR_TEST_RESULTFILE: resultFile,
    CITEDITOR_TEST_SUITE: name,
    CITETOOLS_DIR,
    ...(process.env.MOCHA_GREP ? { MOCHA_GREP: process.env.MOCHA_GREP } : {}),
  };
  console.log(`\n=== suite ${name}  (host ${host}, workspace ${fx.dir})`);
  let ok = host === "web" ? await runWeb(name, fx, testsPath, env, !!ws.expectHostCrash)
    : await runElectron(name, fx, testsPath, env);
  if (ws.expectHostCrash) {
    // no mocha result can come from a killed extension host: the check is that no recorded server outlived it
    const pids = readPids(fx);
    const deadline = Date.now() + 10000;
    while (Date.now() < deadline && pids.some(alive)) await sleep(200);
    const left = pids.filter(alive);
    fs.writeFileSync(resultFile, JSON.stringify({ passes: fs.existsSync(path.join(fx.dir, CRASH_MARKER)) && pids.length
      && !left.length ? 1 : 0, failures: left.length || !pids.length ? 1 : 0, pending: 0 }));
    for (const pid of left) console.error(`suite ${name}: server pid ${pid} outlived the killed extension host (orphan)`);
  }

  // the mocha result must exist and be clean (an exit code alone is not trusted)
  if (!fs.existsSync(resultFile)) {
    console.error(`suite ${name}: no mocha result (tests did not run to the end)`);
    ok = false;
  } else {
    const r = JSON.parse(fs.readFileSync(resultFile, "utf8"));
    console.log(`suite ${name}: ${r.passes} passing, ${r.failures} failing, ${r.pending} pending`);
    if (r.failures) ok = false;
  }
  // deactivation must have stopped every server the suite started
  const pids = readPids(fx);
  const left = pids.filter(alive);
  for (const pid of left) {
    console.error(`suite ${name}: server pid ${pid} still alive after the tests — killing it`);
    try {
      process.kill(-pid, "SIGKILL");
    } catch {
      try { process.kill(pid, "SIGKILL"); } catch { /* gone */ }
    }
    ok = false;
  }
  if (pids.length && !left.length) console.log(`suite ${name}: ${pids.length} server process(es) stopped on deactivate`);
  if (ok && !process.env.KEEP_FIXTURE) fs.rmSync(fx.root ?? fx.dir, { recursive: true, force: true });
  else console.log(`fixture kept: ${fx.dir}`);
  return ok;
}

async function main() {
  // the tests run on synthetic data only: drop citetools path overrides of the calling shell (they would reach the
  // extension host and the server through the inherited environment)
  const clean = cleanEnv();
  for (const k of Object.keys(process.env)) if (!(k in clean)) delete process.env[k];
  const i = process.argv.indexOf("--suite");
  let suites: string[];
  if (i >= 0) {
    suites = (process.argv[i + 1] || "").split(",").filter(Boolean);
    if (!suites.length) {
      console.error("usage: npm run test:suite -- <name>[,<name>...]");
      process.exit(2);
    }
  } else {
    const dir = path.join(ROOT, "out", "test", "suite");
    suites = fs.readdirSync(dir).filter((d) => fs.existsSync(path.join(dir, d, "index.js"))).sort();
  }
  const host = pickHost();
  const failed: string[] = [];
  for (const s of suites) if (!(await runSuite(s, host))) failed.push(s);
  console.log(failed.length ? `\nFAILED suites: ${failed.join(", ")}` : `\nall ${suites.length} suite(s) passed`);
  process.exit(failed.length ? 1 : 0);
}

void main();
