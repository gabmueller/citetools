import * as assert from "assert";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { findCitetoolsDir, findConfigFile, readTomlStrings, resolvePaths } from "../../src/citetoolsConfig";

suite("citetools config (paths for the extension)", () => {
  let tmp: string;
  setup(() => {
    tmp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "citetools-cfg-")));
  });
  teardown(() => fs.rmSync(tmp, { recursive: true, force: true }));

  test("TOML reader: tables, basic/literal strings, comments, skipped arrays and inline tables", () => {
    const r = readTomlStrings(`# comment
top = "x"
[paths]
thesis = "~/thesis"          # LaTeX root
bib = 'refs\\main.bib'
env_files = [".env",
  "other.env"]                # multi-line array
local_pdfs = { A = "a.pdf" }
chapters_dir = "ch \\"q\\""
[chapters.1]
file = "01.tex"
[citeditor]
port = 8765
`);
    assert.strictEqual(r["top"], "x");
    assert.strictEqual(r["paths.thesis"], "~/thesis");
    assert.strictEqual(r["paths.bib"], "refs\\main.bib");
    assert.strictEqual(r["paths.chapters_dir"], 'ch "q"');
    assert.strictEqual(r["paths.env_files"], undefined);
    assert.strictEqual(r["paths.local_pdfs"], undefined);
    assert.strictEqual(r["chapters.1.file"], "01.tex");
    assert.strictEqual(r["citeditor.port"], "8765");
  });

  test("paths relative to the config file, defaults like citetools_config.py, env overrides", () => {
    const cfg = path.join(tmp, "conf", "citetools.toml");
    fs.mkdirSync(path.dirname(cfg));
    fs.writeFileSync(cfg, `[paths]
thesis = "../thesis"
chapters_dir = "tex"
refengine_data = "/abs/refdata"
`);
    const p = resolvePaths(cfg, "/repo", {});
    assert.strictEqual(p.thesis, path.join(tmp, "thesis"));
    assert.strictEqual(p.texRoot, path.join(tmp, "thesis", "tex"));
    assert.strictEqual(p.bib, path.join(tmp, "thesis", "references.bib"));
    assert.strictEqual(p.refengineData, "/abs/refdata");
    assert.strictEqual(p.citeditorData, "/repo/citeditor/data");      // default inside the repository
    const e = resolvePaths(cfg, "/repo", { CITEDITOR_THESIS: "/elsewhere", CITEDITOR_DATA: "/cd", REFENGINE_DATA: "/rd" });
    assert.strictEqual(e.texRoot, "/elsewhere/tex");
    assert.strictEqual(e.citeditorData, "/cd");
    assert.strictEqual(e.refengineData, "/rd");
    const home = resolvePaths(cfg, "/repo", { CITEDITOR_THESIS: "~/t" });
    assert.strictEqual(home.thesis, path.join(os.homedir(), "t"));
  });

  test("no config and no thesis: empty texRoot/bib (the extension stays idle)", () => {
    const p = resolvePaths("", "/repo", {});
    assert.strictEqual(p.thesis, "");
    assert.strictEqual(p.texRoot, "");
    assert.strictEqual(p.bib, "");
    assert.strictEqual(p.refengineData, "/repo/refengine/data");
  });

  test("config file lookup: setting > CITETOOLS_CONFIG > workspace folder > citetools repository", () => {
    const ws = path.join(tmp, "ws");
    const repo = path.join(tmp, "repo");
    fs.mkdirSync(ws);
    fs.mkdirSync(repo);
    assert.strictEqual(findConfigFile("", {}, [ws], repo), "");
    fs.writeFileSync(path.join(repo, "citetools.toml"), "");
    assert.strictEqual(findConfigFile("", {}, [ws], repo), path.join(repo, "citetools.toml"));
    fs.writeFileSync(path.join(ws, "citetools.toml"), "");
    assert.strictEqual(findConfigFile("", {}, [ws], repo), path.join(ws, "citetools.toml"));
    assert.strictEqual(findConfigFile("", { CITETOOLS_CONFIG: "/env.toml" }, [ws], repo), "/env.toml");
    assert.strictEqual(findConfigFile("/set.toml", { CITETOOLS_CONFIG: "/env.toml" }, [ws], repo), "/set.toml");
  });

  test("citetools repository: setting, else the checkout the extension runs from", () => {
    const repo = path.join(tmp, "citetools");
    fs.mkdirSync(path.join(repo, "citeditor", "citeditor"), { recursive: true });
    fs.mkdirSync(path.join(repo, "vscode"));
    assert.strictEqual(findCitetoolsDir("", path.join(repo, "vscode")), "");
    fs.writeFileSync(path.join(repo, "citeditor", "citeditor", "server.py"), "");
    assert.strictEqual(findCitetoolsDir("", path.join(repo, "vscode")), repo);
    assert.strictEqual(findCitetoolsDir("/x", path.join(repo, "vscode")), "/x");
    assert.strictEqual(findCitetoolsDir("", path.join(tmp, "elsewhere")), "");
  });
});
