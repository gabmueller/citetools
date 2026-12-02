# Migrating an existing workspace to citetools + a content repository

Before this repository existed, both tools lived inside a thesis-notes repository, next to their data, with paths and
thesis details written into the code. This guide maps that layout onto **this repository (tooling only)** plus
**your notes repository (content only)**. Paths below are placeholders: `~/thesis` is the LaTeX thesis,
`~/thesis-notes` the notes repository, `~/citetools` a clone of this repository.

## Layout before → after

| before (inside `~/thesis-notes/`) | after |
|---|---|
| `refengine/*.py`, `refengine/workflows/review.js`, `refengine/tests/` | `~/citetools/refengine/` (code; run scripts from there) |
| `refengine/workflows/ch1_prompts/*.md` (thesis-specific prompts) | `~/citetools/refengine/workflows/prompts/*.md` (templates, filled by `workflow_args.py --prompt`) |
| `refengine/pyproject.toml`, `uv.lock`, `.venv/` | `~/citetools/pyproject.toml` (one uv project for both tools) |
| `refengine/data/` (SQLite pool, text index, PDFs, caches, logs) | **stays** in `~/thesis-notes/refengine/data/` → `paths.refengine_data` |
| `refengine/out/` (shortlists, reviews, citation tables) | **stays** → `paths.refengine_out` |
| `refengine/topics.json`, `refengine/seeds_memory*.json` | **stay** → `paths.topics`, `paths.seeds_dir` |
| `refengine/RESUME.md` (run log), scheme/visual scripts with run numbers | **stay** in the notes repository (content) |
| `refengine/skill/SKILL.md`, `.claude/skills/refengine/` | `~/citetools/skills/refengine/SKILL.md` (symlink it into `.claude/skills/`) |
| `citeditor/citeditor/`, `static/`, `tests/`, `run.sh`, `README.md`, `SPEC.md` | `~/citetools/citeditor/` |
| `citeditor/data/` (sqlite, `user_state.json`, `ideas/`, `feedback/`, backups, caches) | **stays** → `paths.citeditor_data` |
| `citeditor/skill/SKILL.md` (symlinked as `.claude/skills/citeditor`) | `~/citetools/skills/citeditor/SKILL.md` |
| `citeditor-vscode/` (VS Code extension) | `~/citetools/vscode/` (rebuild the `.vsix` there: `npm ci && npm run install:server`) |
| extension settings `citeditor.citeditorDir`, `texRoot`, `bib` with the thesis paths as defaults | `citeditor.citetoolsDir` (the clone) + `citeditor.config` (your `citetools.toml`); `texRoot`, `bib`, `db`, `pdfDir` default to the config's paths |
| hard-coded in `lib.py`: thesis path, `CHAPTERS`, default chapter, `.env` paths, time zone | config: `paths.thesis`, `[chapters.N]`, `refengine.default_chapter`, `paths.env_files`, `thesis.timezone` |
| hard-coded own papers (keys, local PDFs, version report) | `[own_papers]` keys, `local_pdfs`, `version_report_keys`, `section` |
| hard-coded per-paper BibTeX fixes in `s9c_bib.py` | `[bib_fixes]` table in the config or `bib_fixes.json` (`paths.bib_fixes`) |
| hard-coded OpenAlex topic filter in `s2_expand.py`, user agents | `refengine.topic_search`, `refengine.user_agent`, `refengine.opencitations_user_agent`, `citeditor.user_agent` |
| hard-coded review prompt text (author, institute, topic, own keys) | `thesis.description`, `thesis.affiliation`, `[chapters.N] topic`, `review_hints`, `own_papers` |
| `citeditor/importer.py` review tags / engine chapters | `[citeditor.review_tags]`, `citeditor.engine_chapters` |
| `CITEDITOR_THESIS` default path in `store.py` | `paths.thesis` (the env variable still overrides) |

## Steps

1. Clone this repository next to the notes repository and install the environment:

       git clone <url> ~/citetools && cd ~/citetools && uv sync

2. Write your config. Keep it in the notes repository (it is content) or anywhere else outside this repository:

       cp ~/citetools/citetools.example.toml ~/thesis-notes/citetools.toml
       export CITETOOLS_CONFIG=~/thesis-notes/citetools.toml      # e.g. in your shell profile
       # or: ln -s ~/thesis-notes/citetools.toml ~/citetools/citetools.toml   (gitignored)

   A config that reproduces the old layout (adjust names; values in `<>` come from your old code):

   ```toml
   [paths]
   thesis = "~/thesis"
   own_bib = "own_publications.bib"
   refengine_data = "~/thesis-notes/refengine/data"
   refengine_out = "~/thesis-notes/refengine/out"
   citeditor_data = "~/thesis-notes/citeditor/data"
   topics = "~/thesis-notes/refengine/topics.json"
   seeds_dir = "~/thesis-notes/refengine"
   env_files = ["~/thesis-notes/.env"]
   feedback_pdf_bases = ["~", "~/thesis-notes"]   # what feedback `source_pdf` paths were relative to

   [thesis]
   description = "<Name>'s cumulative PhD thesis"   # old review prompt: "... of <Name>'s ... thesis (<Institute>; <topic>)"
   affiliation = "<Institute>"
   field = "physics"
   topic = "<old default topic of review.js>"
   timezone = "<old TZ from lib.py, if any>"

   [chapters.3]                     # one table per entry of the old CHAPTERS dict
   file = "03.tex"
   title = "<chapter title>"
   topic = "<topic used for this chapter's review>"

   [own_papers]
   keys = ["P1", "P2"]              # the old own-paper keys
   section = "<section whose sentences cite only own papers>"
   local_pdfs = { P2 = "publications/<file>.pdf" }
   version_report_keys = []         # old verify_quotes.py key list

   [refengine]
   default_chapter = 3                       # old REFENGINE_CHAPTER default
   user_agent = "<old UA string>"            # only matters for HTTP politeness, not for results
   topic_search = '<old TOPIC_SEARCH string>'
   unprefixed_missing_pdfs_chapter = 3       # the chapter that wrote out/missing_pdfs.csv
   pdf_footer = "<old s9b_pdf footer text>"

   [citeditor]
   engine_chapters = [1, 2, 3]               # old ENGINE_SHORTLIST keys

   [citeditor.review_tags]                   # old REVIEW_TAGS; chapters without reviews: []
   3 = [["full", "ch3.json"], ["final", "ch3_final.json"]]
   5 = []

   [bib_fixes.title_fix]                     # old TITLE_FIX / THESES / PAGES_FIX / MANUAL / one-off fixes
   "10.0000/old.doi" = 'Title with $\LaTeX$'
   [bib_fixes.field_fix.SomeKey2002]
   edition = "1"
   ```

3. Check that both tools see the old data, without writing anything:

       cd ~/citetools && uv run python citetools_config.py --paths
       cd refengine && uv run python drive.py status          # counts must match the old status

4. Link the skills into the workspace Claude Code uses (replace the old copies/symlinks):

       ln -sfn ~/citetools/skills/refengine <workspace>/.claude/skills/refengine
       ln -sfn ~/citetools/skills/citeditor <workspace>/.claude/skills/citeditor

5. Start the editor from the new place: `~/citetools/citeditor/run.sh`. It reads the same `citeditor.sqlite` and
   `user_state.json`, so statuses, notes and comments carry over.

   VS Code extension: install the `.vsix` built from `~/citetools/vscode` and set `citeditor.citetoolsDir` and
   `citeditor.config` (user or remote settings). Remove old `citeditor.citeditorDir` / `uvArgs` overrides: the server
   now runs with `uv run` in the citetools project.

6. Once everything works, remove the old code from the notes repository (keep `data/`, `out/`, topics, seed lists,
   resume notes, `citeditor/data/`) and update that repository's `.gitignore` if it relied on the old paths.

## Differences to the old code

- Review prompts name paths absolutely (`<out>/review/…`, `<out>/shortlist/…`, own summaries) instead of relative to
  the refengine directory; the workflow needs its arguments from `workflow_args.py` (it no longer has defaults for the
  chapter, directory or thesis description).
- The thesis-specific chapter-1 prompts became generic templates (`workflows/prompts/`); chapter-specific hints go to
  `[chapters.N] review_hints`.
- The diagram scripts that drew the workflow with the numbers of one particular run are not part of this repository.
- One uv project at the repository root (Python 3.12, `.python-version`); citeditor no longer runs with
  `uv run --no-project --with …`. `s9b_pdf.py` needs `uv run --extra report`.
- `citeditor` reads the chapter list from the config instead of parsing `refengine/lib.py`.
- The VS Code extension has no machine-specific defaults; its integration tests run on the synthetic thesis of the
  Python tests instead of a copy of the real thesis, so the old screenshots with thesis text are not part of the
  repository (`npm run test:suite -- screenshots` makes new ones from the synthetic data).
