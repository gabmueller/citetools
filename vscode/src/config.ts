import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";
import { expandHome, findCitetoolsDir, findConfigFile, resolvePaths } from "./citetoolsConfig";

export interface CiteditorConfig {
  /** the citetools repository (citeditor/, refengine/, citetools_config.py); "" = not found */
  citetoolsDir: string;
  /** the citetools config file (citetools.toml) the paths come from; "" = none found */
  configFile: string;
  /** <citetoolsDir>/citeditor: the server runs here (uv finds the root uv project) */
  citeditorDir: string;
  texRoot: string;
  bib: string;
  db: string;
  port: number;
  live: boolean;
  uvPath: string;
  uvArgs: string[];
  env: Record<string, string>;
  startTimeout: number; // seconds
  pollInterval: number; // ms
  /** how PDFs open: built-in viewer tab (page + quote highlight), LaTeX Workshop's viewer, or the browser */
  pdfViewer: "builtin" | "latex-workshop" | "browser";
  /** refengine PDF folder (<key>.pdf); default <refengine_data>/pdf from the citetools config */
  pdfDir: string;
}

function expand(p: string): string {
  if (!p) return p;
  const ws = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? "";
  p = p.replace(/\$\{workspaceFolder\}/g, ws).replace(/\$\{userHome\}/g, os.homedir());
  p = expandHome(p);
  if (!path.isAbsolute(p) && ws) p = path.join(ws, p);
  return path.normalize(p);
}

/** Root folder of this extension (the folder with its package.json): dist/extension.js or out/src/*.js below it. */
function extensionRoot(): string {
  let d = __dirname;
  for (let i = 0; i < 4; i++) {
    if (fs.existsSync(path.join(d, "package.json"))) return d;
    d = path.dirname(d);
  }
  return path.dirname(__dirname);
}

/**
 * Effective settings. Paths left empty in the settings come from the citetools config (citeditor.config, else
 * $CITETOOLS_CONFIG, else citetools.toml in a workspace folder or in the citetools repository):
 *   texRoot = <paths.thesis>/<paths.chapters_dir>, bib = <paths.thesis>/<paths.bib>,
 *   db = <paths.citeditor_data>/citeditor.sqlite, pdfDir = <paths.refengine_data>/pdf.
 */
export function readConfig(): CiteditorConfig {
  const c = vscode.workspace.getConfiguration("citeditor");
  const env = c.get<Record<string, string>>("env", {});
  const lookupEnv = { ...process.env, ...env };
  const citetoolsDir = findCitetoolsDir(expand(c.get<string>("citetoolsDir", "")), extensionRoot());
  const folders = (vscode.workspace.workspaceFolders ?? []).filter((f) => f.uri.scheme === "file").map((f) => f.uri.fsPath);
  const configFile = findConfigFile(expand(c.get<string>("config", "")), lookupEnv, folders, citetoolsDir);
  const tp = resolvePaths(configFile, citetoolsDir, lookupEnv);
  const citeditorDir = citetoolsDir ? path.join(citetoolsDir, "citeditor") : "";
  const db = expand(c.get<string>("db", "")) || (tp.citeditorData ? path.join(tp.citeditorData, "citeditor.sqlite") : "");
  return {
    citetoolsDir,
    configFile,
    citeditorDir,
    texRoot: expand(c.get<string>("texRoot", "")) || tp.texRoot,
    bib: expand(c.get<string>("bib", "")) || tp.bib,
    db,
    port: c.get<number>("port", 0),
    live: c.get<boolean>("live", true),
    uvPath: c.get<string>("uvPath", "uv"),
    uvArgs: c.get<string[]>("uvArgs", ["run"]),
    env,
    startTimeout: c.get<number>("startTimeout", 120),
    pollInterval: c.get<number>("pollInterval", 3000),
    pdfViewer: c.get<"builtin" | "latex-workshop" | "browser">("pdfViewer", "builtin"),
    pdfDir: expand(c.get<string>("pdfDir", "")) || (tp.refengineData ? path.join(tp.refengineData, "pdf") : ""),
  };
}

/** realpath that tolerates missing files (macOS: /var -> /private/var, so compare real paths). */
export function real(p: string): string {
  try {
    return fs.realpathSync.native(p);
  } catch {
    return path.resolve(p);
  }
}

/** Locate uv: explicit path, PATH, then the usual install locations (GUI-launched VS Code may lack PATH). */
export function findUv(uvPath: string): string {
  if (uvPath && uvPath !== "uv") return uvPath;
  const dirs = [...(process.env.PATH ?? "").split(path.delimiter), "/opt/homebrew/bin", "/usr/local/bin",
    path.join(os.homedir(), ".local", "bin"), path.join(os.homedir(), ".cargo", "bin")];
  for (const d of dirs) {
    if (!d) continue;
    const f = path.join(d, "uv");
    try {
      fs.accessSync(f, fs.constants.X_OK);
      return f;
    } catch {
      /* next */
    }
  }
  return "uv";
}
