/**
 * Fixture builder: a temp workspace with the synthetic thesis and refengine pool of the citeditor Python tests
 * (citeditor/tests/synth.py: invented chapters, keys, papers and PDFs) and a citetools.toml pointing at them. The
 * workspace's .vscode/settings.json only names that config (citeditor.config) and test isolation settings, so the
 * extension finds texRoot, bib, db and pdfDir through the citetools config, as in normal use.
 *
 *   <tmp>/citeditor-<suite>-XXXX/
 *     chapters/*.tex  references.bib  own_papers.bib  main.tex       (synthetic thesis)
 *     refengine/data/{refpool.sqlite,text.sqlite,pdf/}  refengine/out/   (synthetic pool + review outputs)
 *     db/citeditor.sqlite            (created by the server, --import)
 *     citetools.toml
 *     .vscode/settings.json
 *     server.pids                    (helpers.activate() appends server pids; runTest checks they are dead)
 */
import { execFileSync } from "child_process";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";

/** the citetools repository (this extension lives in <citetools>/vscode) */
export const CITETOOLS_DIR = process.env.CITETOOLS_DIR || path.resolve(__dirname, "..", "..", "..", "..");
export const SYNTH = path.join(CITETOOLS_DIR, "citeditor", "tests", "synth.py");

/** Environment without any citetools/citeditor path overrides of the calling shell (tests never touch real data). */
export function cleanEnv(): NodeJS.ProcessEnv {
  const env = { ...process.env };
  for (const k of ["CITETOOLS_CONFIG", "CITEDITOR_THESIS", "CITEDITOR_DATA", "REFENGINE_DATA", "REFENGINE_OUT",
    "THESIS_DIR"]) delete env[k];
  return env;
}

/** Build the synthetic thesis workspace in `dir` (synth.py workspace); returns its citetools.toml. */
export function synthWorkspace(dir: string): string {
  const out = execFileSync("uv", ["run", "--quiet", "python", SYNTH, "workspace", dir],
    { cwd: CITETOOLS_DIR, env: cleanEnv(), encoding: "utf8" });
  const cfg = out.trim().split(/\r?\n/).pop()!;
  if (!fs.existsSync(cfg)) throw new Error(`synth.py did not write a config: ${out}`);
  return cfg;
}

const ISOLATION: Record<string, unknown> = {
  "files.autoSave": "off",
  "git.enabled": false,
  "workbench.startupEditor": "none",
  "security.workspace.trust.enabled": false,
  "extensions.autoCheckUpdates": false,
  "update.mode": "none",
  "telemetry.telemetryLevel": "off",
};

export interface Fixture {
  dir: string;
  chapters: string;
  bib: string;
  db: string;
  pidFile: string;
  settings: Record<string, unknown>;
  /** temp folder to delete afterwards when it is not `dir` itself */
  root?: string;
}

export function buildFixture(suite: string, extraSettings: Record<string, unknown> = {}): Fixture {
  // realpath: on macOS os.tmpdir() is under /var, a symlink to /private/var
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `citeditor-${suite}-`)));
  const config = synthWorkspace(dir);
  const settings: Record<string, unknown> = {
    "citeditor.citetoolsDir": CITETOOLS_DIR,
    "citeditor.config": config,
    "citeditor.port": 0,
    "citeditor.live": false,
    "citeditor.env": { CITEDITOR_BIB_OFFLINE: "1" },
    "citeditor.pollInterval": 1000,
    ...ISOLATION,
    ...extraSettings,
  };
  fs.mkdirSync(path.join(dir, ".vscode"));
  fs.writeFileSync(path.join(dir, ".vscode", "settings.json"), JSON.stringify(settings, null, 2));
  return { dir, chapters: path.join(dir, "chapters"), bib: path.join(dir, "references.bib"),
    db: path.join(dir, "db", "citeditor.sqlite"), pidFile: path.join(dir, "server.pids"), settings };
}

/**
 * A workspace that is NOT the thesis: <tmp>/citeditor-<suite>-XXXX/ holds
 *   paper/paper.tex                 the workspace folder (an unrelated LaTeX paper)
 *   paper/.vscode/settings.json     test isolation settings; citeditor.config names the thesis config below
 *   thesis/                          the synthetic thesis workspace (synthWorkspace) OUTSIDE the workspace folder
 * (fx.dir is the workspace folder; the thesis copy is its sibling). Tests that the extension stays idle there and
 * only starts once a thesis file is opened.
 */
export function buildUnrelatedFixture(suite: string, extraSettings: Record<string, unknown> = {}): Fixture {
  const top = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `citeditor-${suite}-`)));
  const dir = path.join(top, "paper");
  const thesis = path.join(top, "thesis");
  fs.mkdirSync(dir);
  const config = synthWorkspace(thesis);
  fs.writeFileSync(path.join(dir, "paper.tex"), "\\documentclass{article}\n\\begin{document}\n"
    + "Heat flows from hot to cold~\\cite{someone1850}. It is well tested~\\cite{Tested2014}.\n"
    + "\\end{document}\n");
  const settings: Record<string, unknown> = {
    "citeditor.citetoolsDir": CITETOOLS_DIR,
    "citeditor.config": config,
    "citeditor.live": false,
    "citeditor.env": { CITEDITOR_BIB_OFFLINE: "1" },
    ...ISOLATION,
    ...extraSettings,
  };
  fs.mkdirSync(path.join(dir, ".vscode"));
  fs.writeFileSync(path.join(dir, ".vscode", "settings.json"), JSON.stringify(settings, null, 2));
  return { dir, chapters: path.join(thesis, "chapters"), bib: path.join(thesis, "references.bib"),
    db: path.join(thesis, "db", "citeditor.sqlite"), pidFile: path.join(top, "server.pids"), settings, root: top };
}

if (require.main === module) {
  // node out/test/fixture/build.js <suite>  -> prints the fixture dir (for manual runs)
  console.log(buildFixture(process.argv[2] || "manual").dir);
}
