# citetools

Two local tools that help find, check and insert citations in a LaTeX thesis:

- **refengine** builds a literature pool around the thesis (own papers, the thesis bibliography, topic searches, one
  hop of the citation graph), downloads and reads the PDFs, extracts each paper's own claims with a small local model,
  indexes everything, and matches every sentence of a chapter against the pool. A Claude review (optional, via
  Claude Code workflows) then decides per sentence which papers support, qualify or contradict it, with literal quotes
  that are checked mechanically against the PDF text. Output: a citation table per chapter (Markdown, HTML, CSV, PDF)
  and BibTeX for the thesis bibliography.
- **citeditor** is a local web editor (localhost only) for going through a chapter sentence by sentence: it shows the
  suggestions of the review, the engine shortlist, your own reference-idea files and live retrieval for new sentences,
  inserts `\cite{…}` where you click, keeps the bibliography complete on save, and tracks supervisor feedback and
  questions for Claude.
- **citeditor for VS Code** (`vscode/`) is the same workflow inside VS Code's own editor: gutter marks, a suggestions
  side bar, hovers and diagnostics on `\cite` keys, bib sync on save, the refengine PDFs in a built-in viewer tab. It
  starts the citeditor server itself and reads the same config file (`vscode/README.md`).

Nothing here is specific to one thesis: paths, chapters, prompts and per-paper fixes come from one config file.

## Architecture

```
thesis (LaTeX, read-only)          refengine (scripts, run with uv)                              outputs
  main.tex, chapters/*.tex ──┐
  references.bib ────────────┼─► 1 seeds: own papers, bib, memory list, topic searches (OpenAlex, Semantic Scholar)
  own papers .bib ───────────┘   2 expand: OpenCitations graph, relevance ranking (dense + TF-IDF + graph)
                                  3 PDFs: arXiv, open-access links, Unpaywall, Zotero library, manual inbox
                                  4 text: PyMuPDF sentences with page/section/citation flags
                                  5 claims: qwen3:4b picks each paper's own claims by sentence id   (ollama)
                                  6 index: qwen3-embedding:0.6b vectors + SQLite FTS5               (ollama)
                                  7 match: hybrid retrieval per chapter sentence + jevk5 judge       (ollama)  ─► shortlist
                                  8 review: Claude (Opus) per sentence group + skeptic pass          (Claude Code workflow)
                                  9 report: quote check, tables, BibTeX                                          ─► ch<N>_citations.*

citeditor (FastAPI + CodeMirror, http://127.0.0.1:8765)
  reads the thesis chapters, the refengine pool/index/outputs and its own data dir; writes the .tex/.bib only on Save
```

Local models (served by [ollama](https://ollama.com), default `http://127.0.0.1:11434`, configurable):

| model | role |
|---|---|
| `jevk5:4b-v0.3` | decision model (yes/no judgments from option-letter logprobs); a filter, not a verdict |
| `qwen3:4b` | claim extraction with a JSON schema |
| `qwen3-embedding:0.6b` | 1024-d embeddings for the dense index and live search |

The Claude review (stage 8) runs as a Claude Code workflow (`refengine/workflows/review.js`) or as Agent-tool rounds
with the prompt templates in `refengine/workflows/prompts/`. Skills for Claude Code are in `skills/`.

## Requirements

- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 and the dependencies from `pyproject.toml`)
- ollama with the three models above for stages 5–7 and live suggestions (the editor works without it, with keyword
  search only)
- optional: an OpenAlex API key, a Semantic Scholar key and a contact e-mail in a `.env` file (see `.env.example`);
  without an OpenAlex key the shared anonymous budget runs out quickly
- optional: Claude Code for the review stage and the skills; `pdftotext` (poppler) for `verify_quotes.py`

## Quick start

```sh
git clone <url> citetools && cd citetools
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

cd ../citeditor && ./run.sh                      # editor on http://127.0.0.1:8765
cd ../vscode && npm ci && npm run package        # optional: VS Code extension (.vsix), see vscode/README.md
```

See `refengine/README.md`, `skills/refengine/SKILL.md` (stages, options, lessons learned) and
`citeditor/README.md` / `citeditor/SPEC.md` (editor workflow, data formats).

## Pointing it at your thesis

Everything lives in one TOML file, read by both tools: `$CITETOOLS_CONFIG`, else `citetools.toml` in the repository
root. Relative paths are resolved against the config file's directory. The main keys (all in
`citetools.example.toml`, with comments):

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
`REFENGINE_OUT`, `CITEDITOR_DATA`, `REFENGINE_CHAPTER`, `REFENGINE_MAX_CAND`, `OLLAMA_URL`, `CITEDITOR_BIB_OFFLINE`.

Keep content out of this repository: the pool, PDFs, results, topics, seed lists, editor state and the config belong
in your own notes repository (the default content directories inside this repository are gitignored). Moving an
existing setup over: `docs/MIGRATION.md`.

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
docs/MIGRATION.md          from an in-repo setup to tool repo + content repo
```

## Tests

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

The extension tests use the same synthetic thesis and pool (`citeditor/tests/synth.py workspace <dir>` builds a
standalone copy with its own `citetools.toml`).

## License

No license has been chosen yet. Until one is added, all rights are reserved by the author; ask before reusing the
code. The vendored CodeMirror 5 files in `citeditor/static/vendor/` are under their own MIT license.
