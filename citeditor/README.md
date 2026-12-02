# citeditor

Local editor for going through a LaTeX thesis sentence by sentence and inserting citations from the reference
suggestions (refengine review, engine shortlists, reference-idea files, live retrieval). Spec: `SPEC.md`.
All paths (thesis, chapters, bib, refengine data and outputs, citeditor data) come from the shared config
(`../citetools.toml` or `$CITETOOLS_CONFIG`; see `../citetools.example.toml`).

## Start

    cd citeditor && ./run.sh                         # http://127.0.0.1:8765, opens the browser
    ./run.sh --no-live                               # without background retrieval (no index, no ollama)
    ./run.sh --tex-root /tmp/copy/chapters --bib /tmp/copy/references.bib --db /tmp/copy/db.sqlite   # work on a copy

`run.sh` runs the idempotent importer first (`python -m citeditor.importer`), then the server (localhost only).
The ↻ button in the top bar re-imports while the server runs (e.g. after new `data/ideas/chN.json` files).
The tex files are written **only** when you save (button or Ctrl/⌘+S); the bib on save (entries for newly cited keys
only, never changes existing entries) and on "Append to thesis references.bib" (with a confirm dialog). Cite buttons change the editor buffer only.

## Workflow

1. Pick a chapter. Click a sentence (or use `n`/`p`, `o` = next sentence with open suggestions). The right panel shows
   its plain text (spans highlighted), the review note, and the suggestion cards: whole-sentence cards first, then
   one group per span (item of an enumeration, named experiment, clause). Engine candidates hide behind "more (engine)".
2. Per card: **Cite at end** (`~\cite{key}` before the final punctuation, or merged into the `\cite{}` already there),
   **After span**, **At cursor**, **Skip** (next card gets focus), **Reject**, Note, Comment, BibTeX (copy, add to
   `data/additions.bib`, append to `references.bib`). For sentences that need many references: tick cards (`x`) in
   the order you want and **Cite selected** (`g`) inserts one `\cite{a,b,c}` at the end of the sentence (each block
   header has its own button for the cards ticked **in that block**: **Cite N ticked after this span**, or **…at the
   end** for the whole-sentence block; the header stays pinned while you scroll through the block, useful for
   enumerations where every item gets its own references); **…at cursor** (`G` in the panel, `Shift Alt Enter` in the editor)
   puts it at the editor cursor instead (or merges into a `\cite{}` the cursor is on), **…after span** after the first card's span.
3. Edit freely. About 1 s after you stop typing the text is re-segmented; suggestions follow their sentence by text
   (exact, then fuzzy). Joining two sentences shows both sets of cards on the joined sentence without merging them
   for good: split again (or undo) and each set goes back to its own sentence; undo after a reword restores the
   original anchor. Sentences that disappeared show up under **Orphaned**, where you can attach them to the
   current sentence. Plain `- ` bullet lines (draft notes) are units of their own, like `\item`s. New sentences (≥ 6 words, no suggestions) get live suggestions from the pool after a few seconds. Live cards you never touched are dropped again when their sentence is not in the saved file (typed and then undone or discarded), so they do not pile up under Orphaned. "In bib" covers every bib file `main.tex` loads (e.g. `references.bib` and an own-papers bib).
4. Save — **automatically** about 1.5 s after you stop typing (switch **Auto-save** in the top bar; Ctrl/⌘+S
   still saves at once). The previous version goes to `data/backups/` (at most one backup per file every 5 min,
   `CITEDITOR_BACKUP_EVERY` seconds); a file changed on disk meanwhile pauses auto-save until you reload or overwrite. **Missing bib entries are added on save:** every key cited
   in the saved file that no bib file of `main.tex` has gets appended to `references.bib` (backup in `data/backups/`),
   from, in this order, `data/additions.bib`, the refengine publisher entries, the publisher record via doi.org, or the
   pool record. A key of your own that the pool uses under another name (`\cite{dAubrac2024}` for the pool's
   `DeValmont2024`) is matched by surname + year when exactly one paper fits, and written under your key (if that paper is already in the
   bib under another key, nothing is added and the save message names the key to use); keys with
   a letter suffix (`Smith2024b`) are never guessed. Characters pdflatex cannot set (Unicode minus, Greek, math symbols, ligatures) are converted; entries
   without a local PDF get `keywords = {nopdf}`. The save message lists added keys and keys without any source
   (`CITEDITOR_BIB_OFFLINE=1` skips doi.org). if the file changed on disk meanwhile (VS Code), saving is
   refused and you choose reload or overwrite. External edits are detected and offered for reload.

Gutter markers: blue dot = open suggestions, ring = engine candidates only, green = all handled, orange diamond =
review says a citation is needed, purple bar = comment; speech bubble (second column) = supervisor feedback.

## Keyboard

| Where | Keys |
| --- | --- |
| anywhere | `Ctrl/⌘ S` save |
| editor | `Alt ↓/↑` next/previous card · `Shift Alt ↓/↑` next/previous sentence · `Alt Enter` cite focused card at end · `Shift Alt Enter` cite selected cards (or focused card) at cursor · `Esc` leave editor |
| panel | `j/k` cards · `n/p` sentences · `o` next open · `f` next open feedback · `e`/`Enter` cite at end · `a` after span · `u` at cursor · `s` skip · `r` reject · `x` select · `g` cite selected (end) · `G` cite selected at cursor · `m` note · `c` comment · `h` show skipped · `/` search · `i` back to editor · `?` help |

## Adding BibTeX by paste

**+ BibTeX** (top bar) opens a dialog: paste one or more entries (Google Scholar, publisher page), **Check** shows per
entry the proposed key (the refengine pool's key if DOI or title match a pool paper, else FirstAuthorYear, with a/b/…
when taken; editable), whether the paper is already in your bib (then nothing is added: cite that key), and the cleaned
entry (pool DOI added when missing, `month`/`abstract` dropped, LaTeX-unsafe characters converted, `keywords =
{nopdf}` without a local PDF). **Add to references.bib** appends the ticked entries (backup in `data/backups/`) and can
cite them right away at the end of the current sentence or at the cursor.

## Live analysis of a marked part of a sentence

Select at least two words inside the current sentence in the editor: after ~0.7 s a **Selection** box opens below the
sentence with papers for exactly that text: key/author matches of the selection first (`Ferrandi Okonkwo 1991`), then the
hybrid retrieval of the selected text, each with its best passage and the local JevK5 model's rating of how well the
passage supports the selection (P ≥ 0.8 likely supports, ≥ 0.6 may support; a filter, not a verdict). Usually 1–3 s.
Per card: **Cite after selection** (several clicks merge into one `\cite{a,b}` right after the selected text), tick
cards and **Cite N ticked after selection**, **Add as span suggestion** (keeps a card for that span in the sentence
panel). × closes the box. Without the index/ollama (e.g. on a machine with only the git state) it falls back to BM25
and key/author search, unrated.

## Comments for Claude

"Comment" on a sentence, a card or the selected text stores a question. To get answers, tell a Claude Code session in which
the `citeditor` skill is installed (see `../skills/`) **"answer my citeditor comments"**: the `citeditor` skill makes it read the open
comments, research them in the refengine pool/PDFs and reply via the CLI (it never edits the tex itself unless asked).
By hand:

    uv run python -m citeditor.comments list --open     # full context per comment
    uv run python -m citeditor.comments reply 3 "text"  # status -> answered
    uv run python -m citeditor.comments resolve 3

`data/comments_inbox.md` is regenerated after every comment change. The skill `../skills/citeditor/SKILL.md` (linked as
`.claude/skills/citeditor` in your workspace) tells a session how to answer. Replies appear in the panel within a few seconds.

## Supervisor feedback

Reviewer remarks extracted from annotated PDFs live in `data/feedback/*.json` (one file per reviewer and chapter, any
number; format in the docstring of `citeditor/feedback.py`, crops in `data/feedback/img/`). The importer anchors each
item to its current sentence by text (like suggestions, also after edits; items without a sentence are
chapter-level). In the editor:

- Speech-bubble markers in a second gutter column, one colour per reviewer, dimmed when all items of the sentence are
  addressed or won't fix. Click one (or `f` = next sentence with open feedback).
- The Sentence tab shows the item above the citation cards: reviewer, verbatim comment (the marked span is underlined
  in the sentence and in the editor), category, the PDF crop (click to enlarge), "PDF p. N" (opens the annotated PDF
  at that page), the automatic hint ("guess", never the status), status buttons **Open / Addressed / Won't fix /
  Discuss** (with history), your response note (saved automatically) and **Ask Claude**, which creates a linked
  comment: the comments CLI, `comments_inbox.md` and the `citeditor` skill show the feedback context; replies appear
  on the item. Chapter-level items sit in a collapsible bar above the panel.
- The **Feedback** tab lists all items of all reviewers and chapters (chapter-level first) with filters (reviewer,
  chapter, category, status counts); a click jumps to the sentence, switching chapter if needed. Items whose sentence
  is gone appear under **Orphaned**, where you can attach them to the current sentence.
- **Export feedback status** (Feedback tab) writes `data/feedback_status.md`, grouped by reviewer, chapter and
  section, with status and your responses, as the basis for a reply. CLI:

      uv run python -m citeditor.feedback export
      uv run python -m citeditor.feedback list --status open [--reviewer NAME] [--json]
      uv run python -m citeditor.feedback status R3-005 addressed
      uv run python -m citeditor.feedback respond R3-005 "text"

`--reviewer` ignores case and accents and matches part of the name (`renee` finds Renée). Statuses, responses
and history are kept on re-import and stored in `user_state.json` (restored if the sqlite is deleted). Items that
disappear from the feedback files (also when a whole file is removed) are dropped on re-import unless you touched them
(status, response or a linked comment).

## Safety

- The thesis (`paths.thesis` in the config) is written **only** by explicit clicks: Save / Ctrl/⌘+S writes the open `.tex`,
  "Append to thesis references.bib" (after a confirm dialog) writes the bib. Cite buttons only change the editor buffer.
  Startup, import, re-import (↻), live retrieval and comments never write to the thesis.
- Every save is atomic (temp file + rename) and first copies the previous version to `data/backups/` (timestamped;
  bib appends too). If the file changed on disk since loading (e.g. VS Code), saving is refused and you choose reload
  or overwrite.
- For experiments use a copy: `./run.sh --tex-root /tmp/copy/chapters --bib /tmp/copy/references.bib --db /tmp/copy/db.sqlite`.

## Known limitations

- With `--no-live` the manual search is keyword-only (BM25); the vector index is loaded only with live suggestions.
- First opening a chapter with many unsuggested sentences (e.g. a chapter without engine run) keeps ollama busy for a few
  seconds per sentence once; results are stored.
- Initials vs. sentence ends after a capital letter (`by A. Einstein`) are a heuristic.
- A cite at the end of a sentence whose period sits inside a group goes inside the group (`\textit{... x~\cite{k}.}`).
- BibTeX generated for keyless (placeholder) idea refs has only the first author and may lack the journal; it carries
  a "check" note.

## Data

Everything below lives in `paths.citeditor_data` (default `citeditor/data/`, gitignored in this repo; keep it in
your thesis-notes/content repository if you want to version `user_state.json`).

- `data/citeditor.sqlite` (not versioned): suggestions, notes, comments, sentence notes, feedback items.
- `data/user_state.json` (meant to be versioned in your content repository): statuses, notes, comments, feedback status/responses; written on every change. If the sqlite is deleted,
  the next import restores from it.
- `data/ideas/chN.json`: reference ideas (format in `SPEC.md`), `data/additions.bib`: staged BibTeX,
  `data/backups/`: tex/bib backups, `data/index_cache/`: float16 memmap of the refengine vectors (rebuilt when the
  refengine index changes).

## Tests

    uv run pytest                                   # from the repository root
    uv run --extra e2e pytest citeditor/tests/test_e2e.py   # browser tests (needs: uv run --extra e2e playwright install chromium)

All tests run on a small synthetic thesis and a synthetic refengine pool (`tests/fixtures/`, built in a temp dir);
nothing outside the temp dir is read or written. `tests/test_e2e.py` drives chromium (Playwright) and
writes screenshots to `tests/artifacts/`.

## Search tab

Matches by **citation key** (`Ferrandi1991`, prefix `Ferra`), **author surname(s)** (also co-authors, umlauts and LaTeX
accents ignored, multi-part names written together such as `dAubrac`), optionally with a **year** (`Ferrandi Okonkwo
1991`, also glued: `Valmont2024`), and by **title** (three or more title words), over the refengine pool and every bib file the
thesis loads; these hits come first (badge "key match"/"author match"), first authors before co-authors. Then the
text results (dense + BM25 over the pool's sentences). Key/author search needs only the bib, so it also works on a
machine without `refengine/data`.
