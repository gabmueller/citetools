/**
 * Paths from the citetools config (citetools.toml), without VS Code: which config file applies, a minimal TOML reader
 * for its [paths] table, and the same path resolution as citetools_config.py + citeditor/store.py (relative paths
 * against the config file's directory, `~` expanded, env overrides CITEDITOR_THESIS / CITEDITOR_DATA /
 * REFENGINE_DATA). The extension only needs a few paths (texRoot, bib, db, pdfDir) to decide where it works; the
 * Python server reads the full config itself (it gets CITETOOLS_CONFIG).
 */
import * as fs from "fs";
import * as os from "os";
import * as path from "path";

export type Env = Record<string, string | undefined>;

export function expandHome(p: string): string {
  if (p === "~" || p.startsWith("~/")) return path.join(os.homedir(), p.slice(1));
  return p;
}

/** Is `dir` a citetools checkout (has citeditor/citeditor/server.py)? */
export function isCitetoolsDir(dir: string): boolean {
  return !!dir && fs.existsSync(path.join(dir, "citeditor", "citeditor", "server.py"));
}

/**
 * The citetools repository: the setting, else the folder this extension lives in when it is run from a checkout
 * (<citetools>/vscode/dist/extension.js or out/...), else "".
 */
export function findCitetoolsDir(setting: string, extensionRoot: string): string {
  if (setting) return setting;
  const parent = path.dirname(extensionRoot);
  return isCitetoolsDir(parent) ? parent : "";
}

/**
 * The citetools config file: the setting, else $CITETOOLS_CONFIG, else <workspace folder>/citetools.toml, else
 * <citetools>/citetools.toml; "" when none exists (the setting and the env variable are returned even if missing, so
 * the error names them).
 */
export function findConfigFile(setting: string, env: Env, workspaceFolders: string[], citetoolsDir: string): string {
  if (setting) return setting;
  if (env.CITETOOLS_CONFIG) return expandHome(env.CITETOOLS_CONFIG);
  for (const d of [...workspaceFolders, citetoolsDir]) {
    if (!d) continue;
    const f = path.join(d, "citetools.toml");
    if (fs.existsSync(f)) return f;
  }
  return "";
}

/**
 * Minimal TOML reader: string values per table ("paths.thesis" -> "~/thesis"). Basic ("...") and literal ('...')
 * strings; numbers/booleans as their text; arrays and inline tables are skipped (multi-line arrays included).
 * Enough for the [paths] table; not a general TOML parser.
 */
export function readTomlStrings(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  let table = "";
  const lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    if (!line || line.startsWith("#")) continue;
    const t = /^\[\s*([A-Za-z0-9_.\-" ]+?)\s*\]\s*(#.*)?$/.exec(line);
    if (t) {
      table = t[1].replace(/"/g, "").replace(/\s+/g, "");
      continue;
    }
    if (line.startsWith("[[")) {
      table = "\u0000"; // arrays of tables: not used by the extension
      continue;
    }
    const kv = /^("([^"]*)"|[A-Za-z0-9_\-]+)\s*=\s*(.*)$/.exec(line);
    if (!kv) continue;
    const key = (table ? table + "." : "") + (kv[2] ?? kv[1]);
    const v = kv[3];
    if (v.startsWith('"') && !v.startsWith('"""')) {
      const m = /^"((?:[^"\\]|\\.)*)"/.exec(v);
      if (m) out[key] = m[1].replace(/\\(["\\nt])/g, (_s, c: string) => (c === "n" ? "\n" : c === "t" ? "\t" : c));
    } else if (v.startsWith("'") && !v.startsWith("'''")) {
      const m = /^'([^']*)'/.exec(v);
      if (m) out[key] = m[1];
    } else if (v.startsWith("[") || v.startsWith("{")) {
      // skip the (possibly multi-line) value: count brackets outside strings
      let depth = 0;
      let s = v;
      for (;;) {
        for (const c of s.replace(/"(?:[^"\\]|\\.)*"|'[^']*'/g, "").replace(/#.*$/, "")) {
          if (c === "[" || c === "{") depth++;
          else if (c === "]" || c === "}") depth--;
        }
        if (depth <= 0 || i + 1 >= lines.length) break;
        s = lines[++i];
      }
    } else {
      const m = /^([^#\s]+)/.exec(v);
      if (m) out[key] = m[1];
    }
  }
  return out;
}

export interface CitetoolsPaths {
  /** the config file the paths come from ("" = none: defaults inside citetoolsDir) */
  configFile: string;
  thesis: string;
  texRoot: string;
  bib: string;
  citeditorData: string;
  refengineData: string;
}

/** Effective paths as citetools_config.py / citeditor.store resolve them ("" where nothing is configured). */
export function resolvePaths(configFile: string, citetoolsDir: string, env: Env): CitetoolsPaths {
  let raw: Record<string, string> = {};
  if (configFile && fs.existsSync(configFile)) raw = readTomlStrings(fs.readFileSync(configFile, "utf8"));
  const base = configFile ? path.dirname(configFile) : citetoolsDir;
  const p = (v: string | undefined, b = base): string => {
    if (!v) return "";
    const e = expandHome(v);
    return path.normalize(path.isAbsolute(e) || !b ? e : path.join(b, e));
  };
  const thesis = p(env.CITEDITOR_THESIS) || p(raw["paths.thesis"]);
  const underThesis = (key: string, dflt: string) => {
    const v = raw[`paths.${key}`] ?? dflt;
    if (!v) return "";
    const e = expandHome(v);
    if (path.isAbsolute(e)) return path.normalize(e);
    return thesis ? path.join(thesis, e) : "";
  };
  const inRepo = (...parts: string[]) => (citetoolsDir ? path.join(citetoolsDir, ...parts) : "");
  return {
    configFile,
    thesis,
    texRoot: underThesis("chapters_dir", "chapters"),
    bib: underThesis("bib", "references.bib"),
    citeditorData: p(env.CITEDITOR_DATA) || p(raw["paths.citeditor_data"]) || inRepo("citeditor", "data"),
    refengineData: p(env.REFENGINE_DATA) || p(raw["paths.refengine_data"]) || inRepo("refengine", "data"),
  };
}
