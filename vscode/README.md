# citeditor for VS Code

VS Code client for the citeditor server of this repository (`../citeditor`): citation suggestions for the thesis
chapters, right in VS Code's own editor. The extension starts the Python server as a child process (`uv run python -m
citeditor --import ...` in `<citetools>/citeditor`), sends the buffer text to it and applies the edits it returns (character offsets,
mapped with `document.positionAt`). VS Code does the saving; the extension never asks the server to write a `.tex`
file (only bib endpoints write, to `references.bib`).

## Install

### Build the .vsix

    cd citetools/vscode
    npm ci
    npm run package                     # -> citeditor-vscode.vsix (about 50 KB, no node_modules inside)

### Local VS Code

    code --install-extension citeditor-vscode.vsix
    # update: the same command again (add --force to reinstall the same version)
    # remove: code --uninstall-extension local.citeditor-vscode

Or in VS Code: Extensions view → `…` → *Install from VSIX…*. Then *Developer: Reload Window*.

Requirements on the machine that runs the extension: `uv` (PATH, `/opt/homebrew/bin`, `/usr/local/bin`, `~/.local/bin`
or `~/.cargo/bin`, or set `citeditor.uvPath`), a clone of this repository after `uv sync` (`citeditor.citetoolsDir`)
and your citetools config (`citetools.toml`, see the repository README) with the thesis paths.

### Point it at your thesis

The extension uses the same config file as the Python tools. Two settings are enough (user or workspace settings):

```jsonc
{
  "citeditor.citetoolsDir": "~/citetools",                 // the clone (server runs in <citetoolsDir>/citeditor)
  "citeditor.config": "~/thesis-notes/citetools.toml"      // your citetools config
}
```

* `citeditor.config` empty: `$CITETOOLS_CONFIG` of the VS Code process, else `citetools.toml` in a workspace folder,
  else `<citetoolsDir>/citetools.toml`.
* `citeditor.citetoolsDir` empty: the checkout the extension runs from (development: `citetools/vscode`); an
  installed `.vsix` needs the setting.
* From the config the extension takes `texRoot = <paths.thesis>/<paths.chapters_dir>`, `bib = <paths.thesis>/<paths.bib>`,
  `db = <paths.citeditor_data>/citeditor.sqlite` and `pdfDir = <paths.refengine_data>/pdf` (relative paths against the
  config file's folder, `~` expanded, the env overrides `CITEDITOR_THESIS`, `CITEDITOR_DATA`, `REFENGINE_DATA` honoured).
  Each can be overridden by its own setting (`citeditor.texRoot`, `.bib`, `.db`, `.pdfDir`).
* The server gets the config as `CITETOOLS_CONFIG`, so it sees the same refengine pool, chapters and review tags.

Without a thesis path (no config found, no `citeditor.texRoot`) the extension stays idle and says so in the output
channel *citeditor*.

### Remote-SSH (VS Code on a laptop, thesis on another machine)

The extension is a *workspace* extension (`"extensionKind": ["workspace"]`): it runs in the VS Code server on the
remote machine, next to the files, and starts the Python server there. Install it **into the remote VS Code server**,
not into the local app:

* Connected to the remote window, open a terminal in VS Code (it runs on the remote) and run

      code --install-extension /path/on/remote/citeditor-vscode.vsix

  Inside a Remote-SSH terminal `code` is the remote CLI, so this installs into `~/.vscode-server/extensions` on the
  remote. Copy the .vsix there first (`scp citeditor-vscode.vsix host:`), or build it on the remote.
* Or: in the remote window, Extensions view → `…` → *Install from VSIX…* and pick the file; VS Code installs it on
  the side where it runs (the remote). In the Extensions view it then appears under *SSH: <host> – Installed*.
* From a plain shell on the remote (no VS Code terminal), the server's own CLI works too:
  `~/.vscode-server/cli/servers/Stable-*/server/bin/code-server --install-extension citeditor-vscode.vsix`.

All `citeditor.*` path settings (and the config file) are paths **on the remote** (put them in the remote's *Remote [SSH]* settings or in the
workspace `.vscode/settings.json`), and `uv` must be installed there. The server listens on `127.0.0.1` of the remote;
the extension talks to it from the remote side, so no port forwarding is needed. Only the "PDF" links open in your
local browser: the sidebar opens them with `vscode.env.openExternal`, which forwards the `http://127.0.0.1:<port>` port
automatically. (Not tested over a real SSH connection; the test host is the same VS Code server build that
Remote-SSH uses, run locally.)

### What you get

* **Editor** (feature A): a gutter mark per line (blue dot = open suggestions, ring = engine candidates only, green =
  handled, orange diamond = review says a citation is needed), the current sentence highlighted, the spans of its
  suggestions marked; quick fixes (`Cmd+.`) *Cite <key> at end of sentence / after “span” / at cursor / More…*;
  `Shift+Alt+↓/↑` next/previous sentence.
* **Suggestions sidebar** (B, activity bar icon *citeditor*): the cards of the sentence at the cursor, grouped by span,
  with quotes, PDF/DOI/arXiv links, Cite / Skip / Reject, ticks and "cite ticked", the Selection box for selected
  words. `Alt+↓/↑` cards, `Alt+Enter` cite focused card at the end, `Shift+Alt+Enter` cite ticked at the cursor.
* **Cite keys** (C): hover on a key in `\cite{...}` (title, authors, bib status, the reviewed quote for this
  sentence, links); warnings for keys no thesis bib file has, with quick fixes *Did you mean …*, *Add bib entry*,
  *Resolve to <pool key>*.
* **Bib + search** (D): on save (VS Code writes the .tex), missing bib entries are appended to `references.bib` via the
  bib-only endpoint `/api/bib/sync`; *Search Pool* (`Cmd+Alt+F`), *Analyse Selection*, *Paste BibTeX*, *Add Missing Bib
  Entries*.

The extension never asks the server to write a `.tex` file. Save as usual (or turn on `files.autoSave`).

**Only in the thesis.** VS Code activates the extension for every LaTeX file, but it starts its server only in a
window that works on the thesis: a workspace folder is the parent folder of `citeditor.texRoot` (the thesis folder),
lies inside it or contains it, or a file from there is opened. Other LaTeX projects get no server, no diagnostics and
no hovers (the output channel says "idle"). *citeditor: Restart Server* starts it by hand. Cite-key warnings are only
shown for `.tex` files inside the thesis folder.

**Safety nets.** A cite whose position was remembered earlier (the quick fix "at cursor", "Cite after selection" in
the Selection box, the cursor of an open search) is moved through the edits made since; if the text at that place
was replaced, the cite is refused with a message instead of landing in the wrong word. A watchdog process kills the
server if the VS Code extension host dies without shutting it down (crash, kill). Two windows starting at the same
time on the same database take turns (lock file `<db>.start.lock`), and a fixed `citeditor.port` that is already in
use is reported as such.

Screenshots with the synthetic test thesis: `npm run test:suite -- screenshots` writes `test/artifacts/vscode-dark.png`,
`vscode-light.png`, `vscode-hover.png`, `vscode-pdf.png`, `sidebar-real-*.png` (gitignored).


## Where things appear

- **Suggestions view: right side bar** (VS Code's secondary side bar). It opens once by itself the first time you open a
  thesis chapter in a workspace; afterwards VS Code remembers whether it is open. Drag its icon elsewhere if you prefer.
- **PDFs: a tab inside VS Code** (`citeditor.pdfViewer`):
  - `builtin` (default): built-in pdf.js viewer, opens at the quote's page and highlights the quote (button *Quote*
    jumps to it; page buttons, zoom, fit width). The file is read from `citeditor.pdfDir` (default
    `<paths.refengine_data>/pdf` from the citetools config) on the machine the extension runs on, so it works the same over Remote-SSH.
  - `latex-workshop`: LaTeX Workshop's PDF viewer (no page jump).
  - `browser`: the citeditor server's `/pdf/<key>.pdf#page=N` in the browser (previous behaviour).
  A paper without a local PDF falls back to the server URL.

## Settings

| Setting | Default | |
| --- | --- | --- |
| `citeditor.citetoolsDir` | empty = the checkout the extension runs from | citetools clone; server cwd `<citetoolsDir>/citeditor` |
| `citeditor.config` | empty = `$CITETOOLS_CONFIG`, `<workspace>/citetools.toml`, `<citetoolsDir>/citetools.toml` | citetools config |
| `citeditor.texRoot` | empty = `<paths.thesis>/<paths.chapters_dir>` | `--tex-root`; only `.tex` files directly in it are handled |
| `citeditor.bib` | empty = `<paths.thesis>/<paths.bib>` | `--bib` |
| `citeditor.db` | empty = `<paths.citeditor_data>/citeditor.sqlite` | `--db` |
| `citeditor.pdfDir` | empty = `<paths.refengine_data>/pdf` | PDFs for the built-in viewer |
| `citeditor.pdfViewer` | `builtin` | `builtin`, `latex-workshop` or `browser` |
| `citeditor.port` | `0` (free port) | |
| `citeditor.live` | `true` | `false` = `--no-live` (no index / ollama) |
| `citeditor.uvPath` | `uv` (PATH, then /opt/homebrew/bin, ~/.local/bin, …) | |
| `citeditor.uvArgs` | `["run"]` | before `python -m citeditor` (uses the citetools uv project) |
| `citeditor.env` | `{}` | extra server env, e.g. `{"CITEDITOR_BIB_OFFLINE": "1"}` |
| `citeditor.startTimeout` | `120` s | wait for `/api/state` |
| `citeditor.pollInterval` | `3000` ms | `/api/state` polling (data version → refresh) |

Paths accept `~` and `${workspaceFolder}`. Changing a server setting restarts the server. The path settings
(`citetoolsDir`, `config`, `texRoot`, `bib`, `db`, `pdfDir`, `uvPath`, `uvArgs`, `env`) are machine-overridable: under
Remote-SSH set them in the remote's settings. Where the configured thesis does not exist (another machine, a remote
without the thesis) the extension simply stays idle.

Commands (palette, category *citeditor*): Restart Server, Stop Server, Show Server Log, Re-import Suggestions, plus
the feature commands (sentence navigation, suggestion cards, bib/search). Keybindings in LaTeX editors mirror the web
UI (`Alt ↓/↑` cards, `Shift Alt ↓/↑` sentences, `Alt Enter` cite at end, `Shift Alt Enter` cite selected at cursor)
and override VS Code's move/copy-line keys there; rebind them in Keyboard Shortcuts if you prefer.

## Development

    npm ci
    npm run build            # esbuild src/extension.ts -> dist/extension.js, tsc src+test -> out/
    npm run unit             # plain-node unit tests (test/unit/*.test.ts)
    npm run test:webview     # sidebar webview in headless Chromium (Python Playwright via uv)
    npm test                 # all integration suites (test/suite/<name>/)
    npm run test:suite -- smoke              # one suite (comma-separated for several)
    MOCHA_GREP="restart" npm run test:suite -- smoke
    KEEP_FIXTURE=1 npm run test:suite -- smoke   # keep the temp workspace for inspection
    npm run package          # citeditor-vscode.vsix
    npx tsc -p . && uv run --no-project --python 3.12 --with pytest --with playwright==1.65.3 \
        python -m pytest -q -p no:cacheprovider test/webview      # sidebar webview in Chromium (clicks, keys)

Suites: `smoke` (server lifecycle), `editorMarks` (A), `sidebar` (B), `hoverDiagnostics` (C), `bibSearch` (D),
`integration` (all four together: one cite from code action to bib sync, edit bursts, concurrent restarts),
`edits` (remembered positions after edits, undo, already-cited, non-BMP spans, CRLF), `lifecycle` (start failures,
port in use, watchdog, start lock), `orphan` (SIGKILLs its own extension host; the server must die too; web host
only), `unrelated` (a non-thesis LaTeX workspace stays idle) and `screenshots` (writes `test/artifacts/*.png`, web
host only). Browser test of the sidebar webview: `npx tsc -p . && uv run --no-project --python 3.12 --with pytest
--with playwright==1.65.3 python -m pytest -q -p no:cacheprovider test/webview`. Backend endpoints the extension adds to `server.py`:
`/api/bib/keys` (read-only key facts), `/api/bib/sync` (bib step of a save), `/api/bib/add-missing` (bib entries for a
`\cite{...}` fragment); their tests are in `citeditor/tests/test_api.py`.

Layout:

    src/extension.ts            activation: output channel, server, state, version poller, core commands, features
    src/server.ts               ServerManager (spawn uv, free port, wait for /api/state, stop process group)
    src/api.ts                  typed fetch client for the endpoints in citeditor/server.py
    src/state.ts                shared state/event bus (DocAnalysis, CurrentSentence, version/server events)
    src/offsets.ts              server code-point offsets <-> VS Code UTF-16 offsets
    src/changeLog.ts, src/docChanges.ts   remembered positions moved through later document edits
    src/watchdog.ts, src/startLock.ts     server killed with a dead extension host; one start per database
    src/config.ts, src/deps.ts  settings; Deps passed to every feature's register(ctx, deps)
    src/citetoolsConfig.ts      citetools.toml lookup + [paths] resolution (no vscode import; unit-tested)
    src/features/pdfViewer.ts + media/pdfviewer/   built-in pdf.js viewer tab (media/pdfjs/ is copied at build)
    src/features/editorMarks.ts       A: segmentation, decorations, current sentence, sentence navigation
    src/features/sidebar.ts + media/sidebar/   B: suggestions webview view (citeditor.suggestions)
    src/features/hoverDiagnostics.ts  C: hovers, diagnostics, code actions
    src/features/bibSearch.ts         D: pool search, selection analysis, BibTeX paste, bib-only save hook
    test/runTest.ts             integration runner; test/fixture/build.ts temp workspace; test/webDriver.py
    test/suite/<name>/          one suite = index.ts (runMocha) + *.test.ts; helpers.ts shared

### How the integration tests run

Each suite gets a fresh temp workspace built by `uv run python citeditor/tests/synth.py workspace <dir>` from the
repository root: the synthetic thesis of the Python tests (invented chapters, keys and papers), a synthetic refengine
pool with small PDFs, its review outputs and a `citetools.toml` pointing at all of it. The workspace's
`.vscode/settings.json` names only that config (`citeditor.config`) plus port 0, `live: false`,
`CITEDITOR_BIB_OFFLINE=1`, so texRoot, bib, db and pdfDir come from the config as in normal use. The runner removes
`CITETOOLS_CONFIG` and the other path overrides from its environment, so a real setup is never touched. Extra settings
per suite: `test/suite/<name>/fixture.json`; `test/suite/<name>/workspace.json` can ask for `"kind": "unrelated"` (a
non-thesis workspace, thesis copy outside it) or `"expectHostCrash": true` (the runner then checks the recorded
server pids itself after the test killed its extension host). User data / extensions dirs live in `.vscode-test/<suite>/`, so suites
can run in parallel.

Host (`CITEDITOR_TEST_HOST`, auto-detected):

* `electron` — `@vscode/test-electron`, desktop VS Code 1.149.0 (downloaded to `.vscode-test/`). Needs a GUI login
  session; on macOS from a background/SSH shell (`launchctl managername` ≠ `Aqua`) Electron hangs at start.
* `web` — the VS Code **server** build of the same version (`.vscode-test/vscode-server-*-web-1.149.0`, downloaded on
  first use) with `--enable-smoke-test-driver`, and its workbench in headless Chromium (`test/webDriver.py`, Python
  Playwright via `uv`). The extension runs in the server's node extension host — the same host desktop VS Code uses
  for remote workspaces — so `child_process`, `fetch`, commands, providers and webviews behave as on the desktop.

A suite passes only if mocha reports 0 failures (result file) and every server pid the tests recorded is gone after
the extension host shut down (i.e. `deactivate()` stopped the server).

## Updating

After changing the code: `npm run install:server` builds the `.vsix` and installs it into this machine's VS Code
Server (used by Remote-SSH windows) or a local VS Code; then run **Developer: Reload Window**. Bump `version` in
`package.json` (`npm version patch --no-git-tag-version`) so the Extensions view shows the new version.
