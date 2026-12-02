/**
 * Starts/stops the citeditor Python server (uv run python -m citeditor, in <citetools>/citeditor) as a child process.
 *
 * The process is spawned detached (own process group) so stop() can signal uv *and* its python child.
 * Logs go to the "citeditor" output channel. The server is never asked to write a .tex file by the extension:
 * VS Code saves; only bib endpoints write (see api.bibAddMissing).
 */
import { ChildProcess, spawn } from "child_process";
import * as fs from "fs";
import * as net from "net";
import * as path from "path";
import * as vscode from "vscode";
import { ApiClient } from "./api";
import { CiteditorConfig, findUv, readConfig, real } from "./config";
import { acquireStartLock, StartLock } from "./startLock";
import { CiteditorState } from "./state";
import { startWatchdog } from "./watchdog";

/** Is something already listening on 127.0.0.1:port? (another citeditor server, the web UI, any program) */
export function portInUse(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.unref();
    srv.once("error", () => resolve(true));
    srv.listen(port, "127.0.0.1", () => srv.close(() => resolve(false)));
  });
}

export function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      const port = typeof addr === "object" && addr ? addr.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** A start that was superseded by stop()/restart() while it was still starting (not an error to show). */
export class StartCancelled extends Error {
  constructor() {
    super("server start cancelled (stopped or restarted meanwhile)");
  }
}

export class ServerManager implements vscode.Disposable {
  private proc: ChildProcess | undefined;
  /** the server process that reached "ready" (an exit of any other one is a failed start, reported by start()) */
  private readyProc: ChildProcess | undefined;
  private watchdog: ChildProcess | undefined;
  private starting: Promise<void> | undefined;
  private startingEpoch = -1;
  /** bumped by stop(): a start begun in an older epoch gives up (no second process, no stale status) */
  private epoch = 0;
  private stopping = false;
  private _port = 0;
  private _config: CiteditorConfig | undefined;
  private _texRootReal = "";
  private exitWaiters: (() => void)[] = [];

  constructor(
    readonly api: ApiClient,
    readonly state: CiteditorState,
    readonly output: vscode.OutputChannel,
  ) {}

  get pid(): number | undefined {
    return this.proc?.pid;
  }
  /** pid of the watchdog that kills the server group if the extension host dies without deactivate() */
  get watchdogPid(): number | undefined {
    return this.watchdog?.pid;
  }
  get port(): number {
    return this._port;
  }
  get url(): string {
    return this.api.baseUrl;
  }
  /** config the running server was started with */
  get config(): CiteditorConfig | undefined {
    return this._config;
  }
  get running(): boolean {
    return !!this.proc && this.proc.exitCode === null && this.proc.signalCode === null;
  }

  /**
   * Server file name ("02.tex") for a document, or undefined when the document is not a chapter file
   * directly in the configured texRoot. Compares real paths (macOS tmp dirs are symlinks).
   */
  fileFor(doc: vscode.TextDocument | vscode.Uri): string | undefined {
    const uri = doc instanceof vscode.Uri ? doc : doc.uri;
    if (uri.scheme !== "file" || !uri.fsPath.endsWith(".tex")) return undefined;
    const root = this._texRootReal || real(readConfig().texRoot);
    if (real(path.dirname(uri.fsPath)) !== root) return undefined;
    return path.basename(uri.fsPath);
  }

  /** The thesis folder: the parent of the configured texRoot (chapters/, main.tex, references.bib). */
  thesisRoot(): string {
    return real(path.dirname(readConfig().texRoot));
  }

  /** Is this document a file of the thesis (anywhere below the thesis folder)? Diagnostics only check these. */
  inThesis(doc: vscode.TextDocument | vscode.Uri): boolean {
    const uri = doc instanceof vscode.Uri ? doc : doc.uri;
    if (uri.scheme !== "file") return false;
    const root = this.thesisRoot();
    const p = real(uri.fsPath);
    return p === root || p.startsWith(root + path.sep);
  }

  /**
   * Does this window work on the thesis? A workspace folder is the thesis folder, inside it or contains it, or an
   * open document is a thesis file. Otherwise (any other LaTeX project, a remote without the thesis) the extension
   * stays idle: no server, no diagnostics. Needs an existing texRoot.
   */
  relevant(): boolean {
    const cfg = readConfig();
    if (!cfg.texRoot || !fs.existsSync(cfg.texRoot)) return false;
    const root = this.thesisRoot();
    const within = (a: string, b: string) => a === b || a.startsWith(b + path.sep);
    for (const f of vscode.workspace.workspaceFolders ?? []) {
      if (f.uri.scheme !== "file") continue;
      const r = real(f.uri.fsPath);
      if (within(r, root) || within(root, r)) return true;
    }
    return vscode.workspace.textDocuments.some((d) => this.inThesis(d));
  }

  /** Start (no-op if running or starting). Resolves when /api/state answers; rejects on failure. */
  start(): Promise<void> {
    if (this.running && this.state.serverStatus === "ready") return Promise.resolve();
    if (this.starting && this.startingEpoch === this.epoch) return this.starting;
    const epoch = this.epoch;
    const p: Promise<void> = this.doStart(epoch).finally(() => {
      if (this.starting === p) this.starting = undefined;
    });
    this.starting = p;
    this.startingEpoch = epoch;
    return p;
  }

  private async doStart(epoch: number): Promise<void> {
    const cancelled = () => epoch !== this.epoch;
    const cfg = readConfig();
    this._config = cfg;
    this.state.setServerStatus("starting");
    let lock: StartLock | undefined;
    try {
      if (!cfg.citetoolsDir || !fs.existsSync(path.join(cfg.citeditorDir, "citeditor", "server.py")))
        throw new Error(cfg.citetoolsDir ? `citeditor.citetoolsDir has no citeditor/citeditor/server.py: ${cfg.citetoolsDir}`
          : "set citeditor.citetoolsDir to your citetools clone (the folder with citeditor/ and citetools_config.py)");
      if (cfg.configFile && !fs.existsSync(cfg.configFile))
        throw new Error(`citetools config not found: ${cfg.configFile} (citeditor.config or CITETOOLS_CONFIG)`);
      if (!cfg.texRoot)
        throw new Error("no thesis configured: set paths.thesis in citetools.toml (citeditor.config) or citeditor.texRoot");
      if (!fs.existsSync(cfg.texRoot) || !fs.statSync(cfg.texRoot).isDirectory())
        throw new Error(`chapter folder (citeditor.texRoot or paths.thesis/chapters_dir) is not a directory: ${cfg.texRoot}`);
      if (!fs.existsSync(cfg.bib)) throw new Error(`bib (citeditor.bib or paths.thesis/bib) not found: ${cfg.bib}`);
      fs.mkdirSync(path.dirname(cfg.db), { recursive: true });
      this._texRootReal = real(cfg.texRoot);

      if (cfg.port > 0 && await portInUse(cfg.port))
        throw new Error(`port ${cfg.port} (citeditor.port) is already in use, e.g. by another citeditor server or `
          + "the web UI; set citeditor.port to 0 (pick a free port) or to another port");
      // one start at a time per database (another window may be importing into it right now)
      lock = await acquireStartLock(`${cfg.db}.start.lock`, { staleMs: cfg.startTimeout * 1000,
        timeoutMs: cfg.startTimeout * 1000, cancelled,
        onWait: (o) => this.output.appendLine(`[citeditor] waiting: another server is starting on ${cfg.db} (${o})`) });
      if (cancelled()) throw new StartCancelled();
      const port = cfg.port > 0 ? cfg.port : await freePort();
      if (cancelled()) throw new StartCancelled();
      this._port = port;
      const uv = findUv(cfg.uvPath);
      const args = [...cfg.uvArgs, "python", "-m", "citeditor", "--import", "--tex-root", cfg.texRoot,
        "--bib", cfg.bib, "--db", cfg.db, "--port", String(port), ...(cfg.live ? [] : ["--no-live"])];
      this.output.appendLine(`[citeditor] starting: ${uv} ${args.join(" ")}  (cwd ${cfg.citeditorDir})`);
      // the server reads the same citetools config as the extension (refengine pool, chapters, review tags, ...)
      const env = { ...process.env, PYTHONUNBUFFERED: "1", ...(cfg.configFile ? { CITETOOLS_CONFIG: cfg.configFile } : {}),
        ...cfg.env };
      // VS Code's own variables would confuse a python child; harmless but noisy
      delete (env as Record<string, string | undefined>).ELECTRON_RUN_AS_NODE;
      const proc = spawn(uv, args, { cwd: cfg.citeditorDir, env, detached: true, stdio: ["ignore", "pipe", "pipe"] });
      this.proc = proc;
      this.stopping = false;
      if (proc.pid !== undefined) {
        this.watchdog?.kill();
        this.watchdog = startWatchdog(process.pid, proc.pid);
      }
      const pipe = (s: NodeJS.ReadableStream | null) => {
        let buf = "";
        s?.setEncoding("utf8");
        s?.on("data", (d: string) => {
          buf += d;
          const lines = buf.split(/\r?\n/);
          buf = lines.pop() ?? "";
          for (const l of lines) this.output.appendLine(l);
        });
        s?.on("end", () => buf && this.output.appendLine(buf));
      };
      pipe(proc.stdout);
      pipe(proc.stderr);
      let spawnError: Error | undefined;
      proc.on("error", (e) => {
        spawnError = e;
        this.output.appendLine(`[citeditor] spawn error: ${e.message}`);
      });
      proc.on("exit", (code, sig) => {
        this.output.appendLine(`[citeditor] server exited (code ${code}, signal ${sig})`);
        if (this.proc === proc) {
          this.proc = undefined;
          this.api.baseUrl = "";
          if (this.stopping) {
            this.state.setServerStatus("stopped");
          } else if (this.readyProc !== proc) {
            // died while starting: doStart() throws "server exited during start", shown once by the caller
            this.state.setServerStatus("error");
          } else {
            this.state.setServerStatus("error");
            void vscode.window.showErrorMessage("citeditor server stopped unexpectedly.", "Restart", "Show log")
              .then((a) => {
                if (a === "Restart") void vscode.commands.executeCommand("citeditor.restartServer");
                if (a === "Show log") this.output.show(true);
              });
          }
        }
        this.exitWaiters.splice(0).forEach((f) => f());
      });

      const probe = new ApiClient(`http://127.0.0.1:${port}`);
      const deadline = Date.now() + cfg.startTimeout * 1000;
      for (;;) {
        if (cancelled()) throw new StartCancelled(); // stop() already took care of proc
        if (spawnError) throw spawnError;
        if (this.proc !== proc || proc.exitCode !== null || proc.signalCode !== null)
          throw new Error(`server exited during start (code ${proc.exitCode}); see the citeditor output`);
        try {
          const st = await probe.state(2000);
          if (cancelled()) throw new StartCancelled();
          this.readyProc = proc;
          this.api.baseUrl = probe.baseUrl;
          this.output.appendLine(`[citeditor] ready on ${probe.baseUrl} (pid ${proc.pid})`);
          this.state.setServerStatus("ready");
          this.state.setVersion(st.version);
          lock?.release();
          return;
        } catch (e) {
          if (e instanceof StartCancelled) throw e;
          /* not up yet */
        }
        if (Date.now() > deadline) throw new Error(`server did not answer within ${cfg.startTimeout} s`);
        await sleep(300);
      }
    } catch (e) {
      lock?.release();
      if (e instanceof StartCancelled || cancelled() || (e as Error).message === "cancelled") {
        this.output.appendLine("[citeditor] start superseded by stop/restart");
        throw e instanceof StartCancelled ? e : new StartCancelled();
      }
      this.output.appendLine(`[citeditor] start failed: ${(e as Error).message}`);
      await this.stop();
      this.state.setServerStatus("error");
      throw e;
    }
  }

  /** Stop the server (SIGTERM to the process group, SIGKILL after 3 s). */
  async stop(): Promise<void> {
    this.epoch++;
    const proc = this.proc;
    this.api.baseUrl = "";
    if (!proc || proc.pid === undefined) {
      this.proc = undefined;
      if (this.state.serverStatus !== "error") this.state.setServerStatus("stopped");
      return;
    }
    this.stopping = true;
    const exited = new Promise<void>((r) => this.exitWaiters.push(r));
    const kill = (sig: NodeJS.Signals) => {
      try {
        process.kill(-proc.pid!, sig); // whole group: uv + python
      } catch {
        try {
          proc.kill(sig);
        } catch {
          /* gone */
        }
      }
    };
    if (proc.exitCode === null && proc.signalCode === null) {
      kill("SIGTERM");
      const t = setTimeout(() => kill("SIGKILL"), 3000);
      await Promise.race([exited, sleep(5000)]);
      clearTimeout(t);
    }
    // the python grandchild may outlive uv for a moment; make sure the group is gone
    kill("SIGKILL");
    if (this.proc === proc) this.proc = undefined;
    if (this.readyProc === proc) this.readyProc = undefined;
    this.watchdog?.kill();
    this.watchdog = undefined;
    // a start() issued while we waited for the exit owns the status now
    if (!this.starting || this.startingEpoch !== this.epoch) this.state.setServerStatus("stopped");
  }

  async restart(): Promise<void> {
    await this.stop();
    await this.start();
  }

  dispose(): void {
    void this.stop();
  }
}
