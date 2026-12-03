# Quick start: one command

You have a LaTeX document (one file or several chapter files) and a few PDFs of papers you know are relevant.
`citetools start` turns that into a literature pool built around your document and papers, citation suggestions for
every sentence, and the editor open in your browser.

```sh
git clone https://github.com/gabmueller/citetools.git && cd citetools
uv sync
mkdir -p ~/my-paper/papers && cp ~/Downloads/*.pdf ~/my-paper/papers/   # your document lives in ~/my-paper
uv run citetools start ~/my-paper --quick
```

`uv run` needs to be called inside the citetools checkout (or with `uv run --project /path/to/citetools citetools …`);
the project folder can be anywhere.

## The project folder

```
my-paper/
├── main.tex                 the document: a main file with \documentclass and its \input / \include'd chapters,
├── chapters/*.tex           or loose chapter files in the folder or in chapters/
├── references.bib           found via \addbibresource / \bibliography, else any .bib here; created empty if missing
├── papers/                  ← drop PDFs here (any file names, subfolders allowed)
├── .env                     optional API keys (see below)
├── citetools.toml           written by `citetools init` — edit freely
└── .citetools/              pool, PDFs, index, results, editor state (large; git-ignores itself)
```

If the document, the PDFs or the bibliography live elsewhere: `--doc PATH` (a .tex file or folder), `--papers PATH`,
`--bib PATH`. These are stored in `citetools.toml`, so later commands need only the folder.

## Commands

| command | what it does |
|---|---|
| `uv run citetools start <folder>` | `init` (if there is no `citetools.toml` yet) + `run` + `editor` |
| `uv run citetools start <folder> --quick` | the same with a small pool (~150 papers) and fewer searches: a first look in minutes |
| `uv run citetools init <folder>` | detect the document and bibliography, identify the PDFs, write `citetools.toml` and `.citetools/topics.json`, print a summary; no LLM needed |
| `uv run citetools run <folder>` | the pipeline (resumable: re-run to continue or to pick up new PDFs, topics or bib entries) |
| `uv run citetools status <folder>` | what has been done so far (`--json` for scripts) |
| `uv run citetools editor <folder>` | the browser editor on the folder's config |

Options: `--quick`; `--target N` (pool size, default 600, `--quick` 150); `--claims-minutes M` (time for the local claim
extraction per run, default 20, `--quick` 5, `0` = skip; the rest continues on the next run); `--force` (regenerate
config and topics from the document); `--offline` (`init` without OpenAlex lookups); `-v` (show the stage output);
`--port P`, `--no-browser` (editor). `uv run citetools <command> --help` lists them.

A good rhythm: `start --quick` for a first look, then `uv run citetools run <folder>` to grow the pool to the full
size while you work; re-open the editor with `uv run citetools editor <folder>`.

## What `init` does

1. **Document.** Finds the main file (a `.tex` with `\documentclass`; `main.tex`/`thesis.tex` preferred) and follows its
   `\input`/`\include`/`\subfile`/`\import` after `\begin{document}`; every included file with prose becomes a chapter
   (title from its first `\chapter`/`\section`, else from the file name). Without a main file, loose `.tex` files in the
   folder or in `chapters/` are the chapters. A one-file document is one chapter.
2. **Bibliography.** `\addbibresource`/`\bibliography` of the document, else a `.bib` in the folder; if there is none,
   an empty `references.bib` is created so the editor can append to it.
3. **Your PDFs.** For each PDF in `papers/`: the DOI from the PDF metadata or page 1 (accepted only if the paper's title
   is in the PDF, so a cited DOI is not mistaken for the paper's own), else the arXiv id (page 1 stamp or file name),
   else the title (metadata, or the largest text on page 1). OpenAlex resolves it; the paper becomes a seed (weighted
   like your own papers in the citation graph) and the PDF is used as is — it is never downloaded again. PDFs that
   cannot be identified are kept under a key made from the file name and listed.
4. **Search topics** in `.citetools/topics.json`: per chapter (or per section of a one-chapter document) the specific
   chapter title and the most characteristic multi-word terms (TF-IDF against generic scientific prose, `\emph`/
   `\textbf` terms and headings weigh more), plus one topic from your PDFs' OpenAlex keywords. Short terms get the
   document's subject word added ("ballistic transport" → "ballistic transport graphene"). Edit the file before `run` if
   you like: queries already searched are skipped, new ones are searched on the next `run`.
5. **`citetools.toml`** with relative paths, the chapters, and the content directories under `.citetools/`.

## What `run` does

| stage | | |
|---|---|---|
| 1 | your PDFs | new PDFs in `papers/` are identified and added (drop more any time) |
| 2 | bibliography | every entry of the bib resolved and added as a seed (skipped while the bib is unchanged) |
| 3 | topic searches | OpenAlex searches for the queries in `topics.json` |
| 4 | citation graph | references and citing papers of your PDFs and bib entries (OpenCitations + Semantic Scholar metadata) |
| 5 | ranking + selection | relevance to your chapters and topics (embeddings + TF-IDF + graph links); the best `--target` papers |
| 6 | PDFs | open-access versions (publisher, repositories, arXiv); the rest is listed in `.citetools/refengine/out/missing_pdfs.csv` — download those yourself, save them as `<key>.pdf` in `.citetools/refengine/data/manual_inbox/` and `run` again |
| 7 | text | sentences with page numbers |
| 8 | claims + index | a local model picks each paper's own claims (time-boxed per run); search index (vectors + BM25) |
| 9 | match | every sentence of every chapter: hybrid retrieval, local judge, shortlist per chapter |

Every stage is resumable; output is logged to `.citetools/logs/run.log`. The optional Claude review (supports /
qualifies / contradicts with checked quotes) is not part of `run`; see `refengine/README.md`, stage 8.

## Local models (ollama)

`run` checks `http://127.0.0.1:11434` for the three models and prints what is missing:

```sh
ollama pull qwen3-embedding:0.6b    # embeddings: ranking, dense retrieval, live suggestions in the editor
ollama pull qwen3:4b                # each paper's own claims
ollama pull jevk5:4b-v0.3           # yes/no judge that ranks the passages
```

Without them `run` still finishes: ranking uses TF-IDF and graph links only, claims are skipped, matching is BM25 +
literal full-text search without the judge (the editor shows the top retrieved papers per sentence), and the editor
starts without live suggestions. Pull the models and `run` again to upgrade. A shortlist that was made with the judge
is never replaced by a keyword-only one when ollama is down for a later run.

Timing of a `--quick` first run (2 short chapters, 3 dropped PDFs, no OpenAlex key, Apple-silicon laptop): about
16 minutes — searches ~1 min, citation graph ~4 min, ranking 1 min, PDFs 2 min, claims + index ~6 min (claims
time-boxed to 5 min), matching ~1 min per chapter. Re-runs skip what is done and take seconds.

## API keys (optional)

Put them in `<folder>/.env`:

```
OPENALEX_API_KEY=...        # recommended: without a key OpenAlex allows only a small anonymous budget per day
CONTACT_EMAIL=you@example.org   # polite pool for OpenAlex, needed for Unpaywall (more open-access PDFs)
SEMANTIC_SCHOLAR_API_KEY=...    # optional; the public pool works, slowly
```

Without an OpenAlex key, `init` and a `--quick` run usually work; when the anonymous budget runs out, lookups return
nothing (PDFs stay unidentified, searches find nothing) — add a key and run again (everything is cached and resumes).

## The editor

`citetools editor <folder>` (and the end of `start`) imports the shortlists and opens `http://127.0.0.1:8765` (the
next free port if that one is taken): walk the chapters sentence by sentence, see the suggestions with the passage they
rest on, cite with one click, and new entries go to your bib. The same in VS Code: install the extension from
`vscode/` and set `citeditor.config` to `<folder>/citetools.toml` (see `vscode/README.md`).
