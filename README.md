<p align="center">
  <img src="docs/images/banner.svg" alt="citetools — find, check and insert citations in a LaTeX thesis" width="100%">
</p>

<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="uv" src="https://img.shields.io/badge/managed%20with-uv-DE5FE9">
  <img alt="VS Code extension" src="https://img.shields.io/badge/VS%20Code-extension-007ACC?logo=visualstudiocode&logoColor=white">
  <img alt="local models via ollama" src="https://img.shields.io/badge/models-local%20(ollama)-111827">
  <img alt="Claude Code" src="https://img.shields.io/badge/review-Claude%20Code-D97757">
  <img alt="no license yet" src="https://img.shields.io/badge/license-not%20chosen%20yet-lightgrey">
</p>

**citetools** helps you back every sentence of a LaTeX thesis with the right references. It builds a literature pool
around your thesis, reads the papers, proposes citations per sentence **with literal quotes checked against the PDFs**,
and lets you insert them where you write — in the browser or directly in VS Code. Paths, chapters and prompts come
from one config file; nothing here is specific to one thesis.

<table>
<tr>
<td width="33%" valign="top">

### 🔎 refengine
A resumable pipeline: seeds from your bibliography and topics, one hop of the citation graph, PDFs, the papers' own
claims, a hybrid index, and a match for every chapter sentence. An optional Claude review decides *supports /
qualifies / contradicts* per sentence and quotes the paper.

</td>
<td width="33%" valign="top">

### 📝 citeditor
A local web editor (localhost only): walk a chapter sentence by sentence, see the reviewed suggestions, select text
for live suggestions, cite with one click, paste BibTeX. Saves automatically and keeps `references.bib` complete.

</td>
<td width="33%" valign="top">

### 🧩 VS Code extension
The same workflow in VS Code's own editor: gutter marks, a suggestions side bar, code actions, hovers and
diagnostics on `\cite` keys, bib sync on save, and the papers in a PDF tab that opens **at the quote**.

</td>
</tr>
</table>

## Screenshots

<p align="center">
  <img src="docs/images/vscode-overview.png" alt="VS Code: chapter, PDF tab at the quoted page with the quote highlighted, hover on a cite key, suggestions side bar" width="100%">
  <br><sub><b>VS Code</b> — the chapter, the cited paper opened at the quote (highlighted), a hover with the reviewed quote, and the suggestions for the sentence at the cursor.</sub>
</p>

<table>
<tr>
<td width="50%"><img src="docs/images/browser-editor.png" alt="Browser editor: sentence with span highlights and suggestion cards"><br><sub><b>Browser editor</b> — suggestions per sentence and per span, ticked cards cited together.</sub></td>
<td width="50%"><img src="docs/images/browser-selection.png" alt="Browser editor: live suggestions for selected text"><br><sub><b>Live analysis</b> — select words and get papers for exactly that text.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/images/browser-paste.png" alt="Browser editor: paste BibTeX dialog"><br><sub><b>Paste BibTeX</b> — key proposal, duplicate check, cleaned entry, optional cite.</sub></td>
<td width="50%"><img src="docs/images/vscode-dark.png" alt="VS Code dark theme with gutter marks and the suggestions side bar"><br><sub><b>VS Code, dark</b> — gutter marks per sentence, spans highlighted in the text.</sub></td>
</tr>
</table>

<sub>All screenshots show the synthetic test thesis shipped with the tests: every statement, name and key is invented.</sub>

## How it works

```mermaid
flowchart TB
  subgraph IN["📚 Inputs"]
    direction LR
    TEX["chapters/*.tex"]
    BIB["references.bib<br/>own papers"]
    TOP["topics and seeds"]
    API["OpenAlex · Semantic Scholar<br/>OpenCitations · arXiv"]
  end

  subgraph RE["🔎 refengine"]
    direction LR
    C1["<b>1–3 collect</b><br/>seeds · citation graph<br/>ranking · PDFs"]
    C2["<b>4–6 read</b><br/>sentences · own claims<br/>dense + BM25 index"]
    C3["<b>7–9 match and review</b><br/>per sentence · supports /<br/>qualifies · quote check"]
    C1 --> C2 --> C3
  end

  subgraph AI["🤖 Models"]
    direction LR
    OL(["ollama · local<br/>embeddings · claims · judge"])
    CL(["Claude Code<br/>review workflow · optional"])
  end

  OUT[("📦 pool · PDFs · index · citation tables")]

  subgraph ED["✍️ Write"]
    direction LR
    CE["📝 citeditor<br/>in the browser"]
    VS["🧩 VS Code<br/>extension"]
    VS <-->|HTTP| CE
  end

  DONE["📄 your .tex and .bib<br/>\cite{…} inserted · missing entries added"]

  IN --> RE
  AI -.-> RE
  RE --> OUT --> ED --> DONE

  classDef stage fill:#eff6ff,stroke:#3b82f6,color:#1e3a8a
  classDef model fill:#f5f3ff,stroke:#8b5cf6,color:#4c1d95
  classDef out fill:#fffbeb,stroke:#f59e0b,color:#78350f
  classDef ed fill:#ecfdf5,stroke:#10b981,color:#064e3b
  classDef inp fill:#f8fafc,stroke:#94a3b8,color:#0f172a
  class C1,C2,C3 stage
  class OL,CL model
  class OUT,DONE out
  class CE,VS ed
  class TEX,BIB,TOP,API inp
  style IN fill:#ffffff,stroke:#cbd5e1
  style RE fill:#ffffff,stroke:#93c5fd
  style AI fill:#ffffff,stroke:#c4b5fd
  style ED fill:#ffffff,stroke:#6ee7b7
```

**While you write**, the editor closes the loop sentence by sentence:

```mermaid
flowchart LR
  A["✍️ cursor on a sentence<br/>or text selected"] --> B["🔎 reviewed cards<br/>+ live hybrid search"]
  B --> C["⚖️ local model rates<br/>each passage"]
  C --> D["📄 check the quote<br/>in the PDF tab"]
  D --> E["➕ cite at end · after span<br/>· at cursor"]
  E --> F["💾 save → missing<br/>bib entries added"]
  F --> A
  classDef step fill:#eff6ff,stroke:#3b82f6,color:#1e3a8a
  classDef act fill:#ecfdf5,stroke:#10b981,color:#064e3b
  class A,B,C,D step
  class E,F act
```

The local models run in [ollama](https://ollama.com) (default `http://127.0.0.1:11434`, configurable):

| model | role |
|---|---|
| `jevk5:4b-v0.3` | yes/no judgments from option-letter log-probabilities — a filter for ranking, not a verdict |
| `qwen3:4b` | picks each paper's own claims (by sentence id, so quotes stay literal) |
| `qwen3-embedding:0.6b` | 1024-d embeddings for the dense index and live search |

The Claude review (stage 8) runs as a Claude Code workflow (`refengine/workflows/review.js`) or as agent rounds with
the prompt templates in `refengine/workflows/prompts/`; a second, skeptical pass challenges every "qualifies". Every
quote is matched mechanically against the PDF text before it reaches a table. Claude Code skills are in `skills/`.

## Quick start

```sh
git clone https://github.com/gabmueller/citetools.git && cd citetools
uv sync
cp citetools.example.toml citetools.toml        # gitignored; or keep it elsewhere and set CITETOOLS_CONFIG
cp .env.example .env                             # optional API keys
$EDITOR citetools.toml                           # point it at your thesis (see below)
uv run python citetools_config.py --paths        # check what the tools will use
cp examples/topics.example.json <your notes>/topics.json   # then write your own topics
```

<details>
<summary><b>Run the pipeline</b></summary>

```sh
cd refengine
uv run python s1_seed_core.py                    # own papers + thesis bib
uv run python s1_seed_search.py                  # topic searches (+ --memory-file=seeds.json)
uv run python drive.py pool --minutes 60         # expand + rank + select (resumable)
uv run python drive.py process --minutes 120     # PDFs, text, claims, index (needs ollama)
REFENGINE_CHAPTER=1 uv run python s7_match.py    # shortlist for chapter 1
REFENGINE_CHAPTER=1 uv run python workflow_args.py --tag ch1final --groups '[[3,4,5],[8,9]]'   # args for the review workflow
REFENGINE_CHAPTER=1 uv run python s9_report.py ch1final
```

Details: `refengine/README.md`, `skills/refengine/SKILL.md` (stages, options, lessons learned).
</details>

<details>
<summary><b>Start the editors</b></summary>

```sh
cd citeditor && ./run.sh                         # browser editor on http://127.0.0.1:8765
cd vscode && npm ci && npm run install:server    # VS Code extension: build the .vsix and install it
```

In VS Code set `citeditor.citetoolsDir` (this checkout) and `citeditor.config` (your `citetools.toml`), then reload
the window and open a chapter. Over Remote-SSH the extension runs next to the server and the PDFs. Details:
`citeditor/README.md`, `citeditor/SPEC.md`, `vscode/README.md`.
</details>

## Requirements

- [uv](https://docs.astral.sh/uv/) — installs Python 3.12 and the dependencies from `pyproject.toml`
- [ollama](https://ollama.com) with the three models above for stages 5–7, live suggestions and ratings (the editors
  work without it, with keyword and name search only)
- optional: an OpenAlex API key, a Semantic Scholar key and a contact e-mail in `.env` (see `.env.example`); without an
  OpenAlex key the shared anonymous budget runs out quickly
- optional: Claude Code for the review stage and the skills; `pdftotext` (poppler) for `verify_quotes.py`;
  Node.js for the VS Code extension

## Pointing it at your thesis

Everything lives in one TOML file, read by both tools and the extension: `$CITETOOLS_CONFIG`, else `citetools.toml` in
the repository root. Relative paths resolve against the config file's directory.

<details>
<summary><b>Config keys</b> (all in <code>citetools.example.toml</code>, with comments)</summary>

| section | keys |
|---|---|
| `[paths]` | `thesis` (LaTeX root), `chapters_dir`, `bib`, `own_bib`; content dirs `refengine_data`, `refengine_out`, `citeditor_data`; `topics`, `seeds_dir`, `bib_fixes`, `own_summaries`, `zotero_db`, `zotero_storage`, `env_files`, `feedback_pdf_bases` |
| `[thesis]` | `author`, `description`, `affiliation`, `field` (e.g. "physics", used in model prompts), `topic`, `timezone` |
| `[chapters.N]` | `file`, `title`, `topic`, `review_hints` — one table per chapter the tools should handle |
| `[own_papers]` | `keys`, `section`, `local_pdfs`, `version_report_keys` |
| `[refengine]` | `default_chapter`, `user_agent`, `opencitations_user_agent`, `topic_search`, `pdf_footer`, `unprefixed_missing_pdfs_chapter` |
| `[ollama]` | `url`, `judge_model`, `generate_model`, `embed_model` |
| `[citeditor]` | `port`, `user_agent`, `engine_chapters`, `review_tags` |
| `[bib_fixes]` | optional per-paper BibTeX corrections (`title_fix`, `theses`, `pages_fix`, `manual`, `field_fix`) |

Environment variables still override single values: `THESIS_DIR` / `CITEDITOR_THESIS`, `REFENGINE_DATA`,
`REFENGINE_OUT`, `CITEDITOR_DATA`, `REFENGINE_CHAPTER`, `REFENGINE_MAX_CAND`, `OLLAMA_URL`, `CITEDITOR_BIB_OFFLINE`,
`CITEDITOR_BACKUP_EVERY`.
</details>

> [!TIP]
> Keep content out of this repository: the pool, PDFs, results, topics, seed lists, editor state and your config
> belong in your own notes repository (the default content directories here are gitignored). Moving an existing setup
> over: [`docs/MIGRATION.md`](docs/MIGRATION.md).

## Repository layout

<details>
<summary>Show</summary>

```
citetools_config.py        shared config loader (stdlib only)
citetools.example.toml     config template
pyproject.toml, uv.lock    one uv project for both tools
refengine/                 pipeline scripts, workflows/review.js, workflows/prompts/, tests/t_jevk5.py (ollama smoke test)
citeditor/                 citeditor package, static/ (vendored CodeMirror 5), tests/ (synthetic fixtures), run.sh
vscode/                    VS Code extension for citeditor (TypeScript; src/, media/, test/)
skills/                    Claude Code skills (symlink into .claude/skills/ of your workspace)
examples/                  made-up topics, seed list and bib-fix files showing the formats
docs/                      MIGRATION.md, README images
```
</details>

## Tests

Everything runs on a synthetic thesis and paper pool, so the tests need none of your data.

<details>
<summary>Show commands</summary>

```sh
uv run pytest                                                   # citeditor tests on a synthetic thesis + pool
uv run --extra e2e playwright install chromium                  # once, for the browser tests
uv run --extra e2e pytest citeditor/tests/test_e2e.py
uv run python refengine/tests/t_jevk5.py                        # needs ollama with the models

cd vscode && npm ci
npm run unit                                                    # extension unit tests (plain node)
npm run test:webview                                            # suggestions webview in headless Chromium
npm test                                                        # VS Code integration suites (downloads VS Code once)
```

`citeditor/tests/synth.py workspace <dir>` builds a standalone copy of the synthetic workspace with its own
`citetools.toml` (used by the extension tests and for the screenshots above).
</details>

## License

No license has been chosen yet. Until one is added, all rights are reserved by the author; ask before reusing the
code. The vendored CodeMirror 5 files in `citeditor/static/vendor/` and pdf.js (bundled into the VS Code extension at
build time) are under their own licenses (MIT, Apache-2.0).
