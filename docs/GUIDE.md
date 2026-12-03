# citetools — guide

The README shows the short way in. This guide has the details: what happens in each step, the models, setting
things up by hand, the config file, and the tests.

- [What happens when you run it](#what-happens-when-you-run-it)
- [Models](#models)
- [The Claude review (optional)](#the-claude-review-optional)
- [The editors](#the-editors)
- [Setting it up by hand](#setting-it-up-by-hand)
- [The config file](#the-config-file)
- [Keeping your content separate](#keeping-your-content-separate)
- [Repository layout](#repository-layout)
- [Tests](#tests)

## What happens when you run it

`citetools start <folder>` (see [QUICKSTART-CLI.md](QUICKSTART-CLI.md) for all options) runs these stages. Every
stage is resumable: run it again and it continues where it stopped.

| # | stage | what it does |
|---|---|---|
| 1 | seeds | your dropped papers, your bibliography, topic searches (OpenAlex, Semantic Scholar) |
| 2 | expand | one hop of the citation graph (OpenCitations), ranked by relevance to your text |
| 3 | PDFs | arXiv, open-access links, Unpaywall, a Zotero library, or files you drop in |
| 4 | text | sentences with page, section and citation flags (PyMuPDF) |
| 5 | claims | a small local model marks each paper's own results, by sentence id, so quotes stay literal |
| 6 | index | dense vectors plus a keyword index (SQLite FTS5) |
| 7 | match | every sentence of your document against the pool, ranked by a local judge model |
| 8 | review | optional: Claude decides *supports / qualifies / contradicts* per sentence, with quotes |
| 9 | report | quotes checked against the PDF text; tables per chapter (md, html, csv, pdf) and BibTeX |

## Models

The local models run in [ollama](https://ollama.com) (default `http://127.0.0.1:11434`, configurable). Without
ollama, citetools still works with keyword and name search, just without claims, embeddings and ratings.

| model | role |
|---|---|
| `jevk5:4b-v0.3` | yes/no judgments from option-letter log-probabilities; used to rank, not as a verdict |
| `qwen3:4b` | picks each paper's own claims (by sentence id) |
| `qwen3-embedding:0.6b` | 1024-d embeddings for the dense index and live search |

```sh
ollama pull jevk5:4b-v0.3 && ollama pull qwen3:4b && ollama pull qwen3-embedding:0.6b
```

## The Claude review (optional)

Stage 8 runs in [Claude Code](https://claude.com/claude-code), either as a workflow (`refengine/workflows/review.js`)
or as agent rounds with the prompt templates in `refengine/workflows/prompts/`. A second, skeptical pass challenges
every "qualifies"; every quote is matched mechanically against the PDF text before it reaches a table. The skills in
`skills/` teach Claude Code how to run the pipeline and answer questions from the editor.

## The editors

- **Browser editor** (`citeditor/`): `uv run citetools editor <folder>` or `cd citeditor && ./run.sh`, then
  http://127.0.0.1:8765. Details: [`citeditor/README.md`](../citeditor/README.md), [`citeditor/SPEC.md`](../citeditor/SPEC.md).
- **VS Code extension** (`vscode/`): `cd vscode && npm ci && npm run install:server`, then set
  `citeditor.citetoolsDir` (this checkout) and `citeditor.config` (your `citetools.toml`) and reload the window.
  Over Remote-SSH the extension runs next to the server and the PDFs. Details: [`vscode/README.md`](../vscode/README.md).

<table>
<tr>
<td width="50%"><img src="images/browser-editor.png" alt="Browser editor with suggestion cards"><br><em>Browser editor — suggestions per sentence and span, cite with one click.</em></td>
</tr>
<tr>
<td width="50%"><img src="images/browser-paste.png" alt="Paste BibTeX dialog"><br><em>Paste BibTeX — key proposal, duplicate check, cleaned entry, optional cite.</em></td>
<td width="50%"><img src="images/vscode-dark.png" alt="VS Code dark theme with gutter marks and suggestions"><br><em>VS Code — gutter marks per sentence, spans highlighted in the text.</em></td>
</tr>
</table>

## Setting it up by hand

If you prefer full control over each step:

```sh
uv sync
cp citetools.example.toml citetools.toml        # gitignored; or keep it elsewhere and set CITETOOLS_CONFIG
cp .env.example .env                             # optional API keys
$EDITOR citetools.toml                           # point it at your thesis (see below)
uv run python citetools_config.py --paths        # check what the tools will use
cp examples/topics.example.json <your notes>/topics.json   # then write your own topics

cd refengine
uv run python s1_seed_core.py                    # own papers + thesis bib
uv run python s1_seed_search.py                  # topic searches (+ --memory-file=seeds.json)
uv run python drive.py pool --minutes 60         # expand + rank + select (resumable)
uv run python drive.py process --minutes 120     # PDFs, text, claims, index (needs ollama)
REFENGINE_CHAPTER=1 uv run python s7_match.py    # shortlist for chapter 1
REFENGINE_CHAPTER=1 uv run python workflow_args.py --tag ch1final --groups '[[3,4,5],[8,9]]'   # args for the review workflow
REFENGINE_CHAPTER=1 uv run python s9_report.py ch1final
```

More on each stage: [`refengine/README.md`](../refengine/README.md) and [`skills/refengine/SKILL.md`](../skills/refengine/SKILL.md)
(options and lessons learned).

**Optional keys** in `.env` (see `.env.example`): an OpenAlex API key (without it the shared anonymous budget runs
out quickly), a Semantic Scholar key, a contact e-mail. `pdftotext` (poppler) is used by `verify_quotes.py`.

## The config file

Everything lives in one TOML file, read by both tools and the extension: `$CITETOOLS_CONFIG`, else `citetools.toml`
in the repository root (`citetools init` writes one into your project folder). Relative paths resolve against the
config file's directory. All keys are in `citetools.example.toml`, with comments.

| section | keys |
|---|---|
| `[paths]` | `thesis` (LaTeX root), `chapters_dir`, `bib`, `own_bib`; content dirs `refengine_data`, `refengine_out`, `citeditor_data`; `topics`, `seeds_dir`, `bib_fixes`, `own_summaries`, `zotero_db`, `zotero_storage`, `env_files`, `feedback_pdf_bases` |
| `[thesis]` | `author`, `description`, `affiliation`, `field` (e.g. "physics", used in model prompts), `topic`, `timezone` |
| `[chapters.N]` | `file`, `title`, `topic`, `review_hints` — one table per chapter |
| `[own_papers]` | `keys`, `section`, `local_pdfs`, `version_report_keys` |
| `[refengine]` | `default_chapter`, `user_agent`, `opencitations_user_agent`, `topic_search`, `pdf_footer`, `unprefixed_missing_pdfs_chapter` |
| `[ollama]` | `url`, `judge_model`, `generate_model`, `embed_model` |
| `[citeditor]` | `port`, `user_agent`, `engine_chapters`, `review_tags` |
| `[bib_fixes]` | optional per-paper BibTeX corrections (`title_fix`, `theses`, `pages_fix`, `manual`, `field_fix`) |

Environment variables override single values: `THESIS_DIR` / `CITEDITOR_THESIS`, `REFENGINE_DATA`, `REFENGINE_OUT`,
`CITEDITOR_DATA`, `REFENGINE_CHAPTER`, `REFENGINE_MAX_CAND`, `OLLAMA_URL`, `CITEDITOR_BIB_OFFLINE`,
`CITEDITOR_BACKUP_EVERY`.

## Keeping your content separate

The pool, PDFs, results, topics, seed lists, editor state and your config belong in your project or notes folder, not
in this repository (the default content directories here are gitignored). Moving an existing in-repo setup over:
[`MIGRATION.md`](MIGRATION.md).

## Repository layout

```
citetools_config.py        shared config loader (stdlib only)
citetools.example.toml     config template
pyproject.toml, uv.lock    one uv project for both tools
refengine/                 pipeline scripts, workflows/review.js, workflows/prompts/, tests/t_jevk5.py (ollama smoke test)
citeditor/                 citeditor package, static/ (vendored CodeMirror 5), tests/ (synthetic fixtures), run.sh
vscode/                    VS Code extension for citeditor (TypeScript; src/, media/, test/)
skills/                    Claude Code skills (symlink into .claude/skills/ of your workspace)
examples/                  made-up topics, seed list and bib-fix files showing the formats
docs/                      this guide, MIGRATION.md, images and their sources (docs/src/)
```

## Tests

Everything runs on a synthetic thesis and paper pool, so the tests need none of your data.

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
`citetools.toml` (used by the extension tests and for the README screenshots).
