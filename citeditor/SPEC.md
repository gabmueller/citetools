# citeditor — spec

A local web editor for going through the thesis LaTeX sentence by sentence and inserting citations from reference suggestions. It builds on `../refengine` (paper pool, PDFs, text index, reviewed citation suggestions).

Requested by the user (2026-11-28). This file is the contract between the build agent and the reference-idea agents, so keep the data formats stable.

## Hard constraints
- The manuscript (`paths.thesis` in the citetools config, typically its own git repo) is read-only for Claude. The tool writes `.tex` and `.bib` files there **only on an explicit user action in the UI** (save, cite click, append bib entry), never on startup, import or background work. Tests, development and demos run on **copies** in a temp directory (`--tex-root`). After the workflow, `git -C <thesis> status` must be clean.
- Everything the tool creates lives in its data dir (`paths.citeditor_data`, default `citeditor/data/`: `citeditor.sqlite`, backups, exports).
- Run with `uv` (root `pyproject.toml`, `uv run ...`). Python ≥3.12. Prefer stdlib + few deps (e.g. `fastapi`/`uvicorn` or `aiohttp`; `numpy` for retrieval). The frontend uses vendored static files (CodeMirror 5 from cdnjs, downloaded once into `static/vendor/`, so it works offline). No build step and no node.
- Start: `cd citeditor && ./run.sh` → opens `http://127.0.0.1:8765`. Bind to localhost only.

## Chapters
The chapters configured in the `[chapters]` table of the citetools config (shared with refengine), files in `paths.chapters_dir`. Also allow any other `.tex` in `chapters/` (with no imported suggestions; live suggestions still work).

## Sentences and anchoring (the core)
- The **segmenter** splits a `.tex` file into sentence units with char offsets `[start, end)` in the raw file, line numbers, section, a cleaned plain text (`clean_tex` logic from `refengine/s7_match.py`, with cites removed), and the existing `\cite{...}` keys inside. It skips comments and math environments. It includes figure/table captions and `\item`s (each item is its own unit). It must not split at `e.g.`, `i.e.`, `et al.`, `Fig.`, `Eq.`, `Ref.`, `Sec.`, `cf.`, `vs.`, `resp.`, decimals or `~\cite{}`.
- A suggestion is **anchored by text, not by line**: `anchor` = the normalized plain text of its sentence when it was created (lowercase, whitespace collapsed, cites and punctuation stripped). After every edit or reload, each suggestion maps to the current sentence by (1) exact normalized match, (2) best fuzzy match (e.g. difflib ratio or token-set similarity ≥ 0.72, nearest to the old line when tied), or (3) it becomes **orphaned** and is listed in an "Orphaned" panel. On a fuzzy re-anchor, store the new anchor and keep the old one in the history.
- **Sub-sentence spans:** a suggestion may have `span` = an exact substring of the sentence's plain text (a listed item, a named experiment, a clause). The UI highlights the span and offers "cite after span", which inserts after the span's end in the raw tex. This requires mapping the plain text back to raw offsets, so keep an offset map in the segmenter. If the span no longer appears, the suggestion falls back to sentence level and shows a marker.

## Data model (`data/citeditor.sqlite`)
- `papers`: read live from `<refengine data>/refpool.sqlite` (key, title, authors, year, venue, doi, arxiv, pdf path). Never copied, never written.
- `suggestions(id, chapter_file, anchor, anchor_line_hint, span, key, title, authors, year, doi, arxiv, in_pool, verdict, qual, confidence, reasoning, quote, page, quote_check, source, source_detail, status, created, updated, history_json)`
  - `source` ∈ `review` (Claude-reviewed refengine output, `out/review/*.json` + `out/ch*_citations.csv`), `ideas` (the new reference-idea files, see below), `engine` (refengine shortlists `out/shortlist/ch*.json`, judge scores only), `live` (background retrieval for new/changed sentences).
  - `verdict`: keep the refengine vocabulary (`supports`, `review`, `qualifies`, `contradicts`, `example`, `background`, `method`, `no citation`, ...) and show it as a coloured badge.
  - `status` ∈ `open`, `cited` (its key is present in the sentence's `\cite`, detected live), `skipped`, `rejected`. Skipping moves on to the next suggestion; skipped items stay reachable behind a toggle.
- `notes(id, suggestion_id NULL, chapter_file, anchor, text, created)`: the user's own remarks on a suggestion or sentence, shown inline.
- `comments(id, chapter_file, anchor, line_hint, span, suggestion_id NULL, text, status open|answered|resolved, created, reply, reply_by, replied)`: questions for Claude, answered later by an agent (see "Agent comments").
- Keep sentence-level metadata from imports (e.g. a review's `note` or `needs_citation`) in `sentence_notes(chapter_file, anchor, source, needs_citation, note)`.

## Imports (idempotent: `uv run python -m citeditor.importer`)
1. Reviewed suggestions per configured chapter N: `<refengine out>/review/<tag>_g*.json` (tags per chapter in priority order from `citeditor.review_tags` in the config, default `chNfinal`; the CSVs `out/chN_citations.csv` are the authoritative current set, the JSONs give statement notes). Anchor by statement text: the CSV's `statement` column and the shortlist `text`. Import every suggestion row incl. `qualifies` caveats (they are remarks) and `no citation` statements (as sentence notes).
2. Engine shortlists `<refengine out>/shortlist/ch{N}.json` (chapters in `citeditor.engine_chapters`, default all): the top candidates per statement that the review did not keep, as `source=engine`, collapsed behind "more (engine)".
3. Reference ideas `data/ideas/ch{N}.json` (format below).
Dedup on (chapter, anchor, span, key). On re-import, keep user status, notes and comments.

## Reference-idea files (`data/ideas/chN.json`)
Produced by separate agents (memory plus pool search), one file per chapter. They focus on what the engine misses: broad sentences that need several references (example setups, research directions, up to ~10), separate references for the items of an enumeration, and sentences without suggestions.
```json
{
  "chapter": 2, "file": "02.tex", "generated": "2026-11-29", "method": "short free text",
  "items": [
    {
      "sentence_tex": "verbatim excerpt of the raw sentence as it stands in the .tex (≥ 8 words, enough to anchor uniquely)",
      "line_hint": 57,
      "span": "exact substring of the sentence's plain text, or null for the whole sentence",
      "role": "e.g. 'list of example experiments', 'each item', 'broad: research directions'",
      "refs": [
        {
          "key": "pool or references.bib key, or null if not in either",
          "title": "...", "authors": "First Author et al.", "year": 2020,
          "doi": "10.xxxx/...", "arxiv": "2001.00001",
          "in_pool": true, "in_bib": false,
          "verdict": "supports|example|review|background|method|qualifies",
          "confidence": "high|medium|low",
          "reasoning": "one or two sentences why it fits this sentence or span",
          "quote": "exact sentence from the paper (pool text) or from its abstract; empty if none",
          "page": 3,
          "quote_check": "exact|abstract|none",
          "source": "memory|pool-search"
        }
      ]
    }
  ]
}
```
The importer anchors `sentence_tex` by normalizing it the same way as the segmenter and matching the sentence that contains it (substring first, then fuzzy). Refs without `key` get a generated placeholder key (`FirstauthorYYYY`, marked "not in pool/bib") and show their DOI link.

## UI (single page)
- **Left: editor** (CodeMirror 5, LaTeX mode, line numbers, soft wrap), chapter switcher, save button + Ctrl/Cmd+S, dirty indicator. Sentences are subtly delimited. The current sentence (where the cursor is, or a click) is highlighted. A gutter/margin marker per sentence shows its state: has open suggestions / all done / needs citation per review / has comments. Free editing of any kind is possible: type, paste, delete, add sentences.
- **Right: suggestion panel** for the current sentence: the sentence's plain text with spans highlighted, the sentence-level review note, then suggestion cards grouped by span ("whole sentence" first, then each span in sentence order). Card: key (+ "in bib" / "not in bib" badge), title, authors, year, venue, verdict + confidence badges, source badge, reasoning, the **exact quote** with page, links (local PDF opened at `#page=N` via a server route that serves `<refengine data>/pdf/<key>.pdf`, DOI, arXiv), user notes (add/edit inline), comment button. Actions: **Cite at end** (inserts `~\cite{key}` before the sentence's final punctuation, or merges the key into a `\cite{...}` already there), **Cite after span** (when a span exists), **Cite at cursor**, **Skip** (marks skipped and focuses the next card), **Reject**, and multi-select checkboxes with "Cite selected together" (one `\cite{a,b,c}`, order as selected; at the end, at the editor cursor or after the first card's span) for sentences that need many references. Already cited keys show as cited (detected from the tex).
- Navigation: buttons and keys for previous/next sentence, next sentence with open suggestions, next card (`j`/`k` only when the editor is not focused; also Alt+↑/↓ in the editor). A chapter overview strip with counts (open/cited/skipped per section).
- A **manual search** box in the panel: free-text hybrid pool search (as in `refengine/search.py`), results shown as cards with the same actions, to cite papers that were never suggested.
- **Comments:** on a sentence, a span (current selection) or a card. They show in the panel with status and, once answered, Claude's reply. An "All comments" view.
- **Bib:** `in_bib` = key present in the thesis bib (`paths.bib`, plus every bib file `main.tex` loads; re-read on change). For keys not in the bib: "Copy BibTeX" and "Add to staging bib" (`data/additions.bib`). BibTeX comes from `<refengine out>/*candidates.bib` / `thesis_bib_additions*.bib` if present, else is generated from the pool record. "Append to thesis references.bib" exists, needs a confirm dialog, and is the only write to the bib.
- Saving writes atomically (temp file + rename), keeps a timestamped backup of the previous version in `data/backups/` and refuses to overwrite if the file changed on disk since loading (shows a reload/merge prompt). Poll for external changes (e.g. the user edits in VS Code) and offer reload when not dirty.

## Background updates
- The client sends the buffer (debounced ~1 s after typing stops) to `/api/segment`. The server re-segments, re-anchors all suggestions, and returns sentences + suggestion mapping. The UI updates markers without losing the cursor or scroll position.
- New or substantially changed sentences (no suggestion anchored, ≥ 6 words, not already processed for this anchor) are queued for **live retrieval** in a background worker: hybrid dense + BM25 search over the refengine index (reuse `refengine/s7_match.py` `Index`, `QUERY_INSTR`, `rrf`, and `llm.embed`; ollama at `ollama.url` from the config, default 127.0.0.1:11434). The index loads lazily in the worker thread at startup with a status indicator, since it is ~525 k float16 vectors and memory matters, so keep float16 or a memory map. Optionally run the JevK5 judge (`llm.jevk5_decide`, criterion as in s7) on the top ~8 candidates. Results become `source=live` suggestions with the best passage as quote and the judge probability in `reasoning`. If ollama or the index is unavailable, the editor still works and shows "live suggestions offline".
- The UI polls (or uses SSE) for new live suggestions and the worker status.

## Agent comments
- `uv run python -m citeditor.comments list [--open] [--json]` prints open comments with full context: chapter, current line, sentence plain text + raw tex, span, suggestion (key, title, reasoning, quote) and the user's notes.
- `uv run python -m citeditor.comments reply <id> "text" [--by claude]` stores a reply (status `answered`); `resolve <id>`.
- `data/comments_inbox.md` is regenerated after each comment change, so an agent can also just read it.
- A skill `../skills/citeditor/SKILL.md` (symlinked into the workspace's `.claude/skills/citeditor/`, the same way as refengine) that tells a Claude session how to answer comments: read the list, research using the refengine pool/search and PDFs, reply via the CLI, and never edit the tex itself unless the user asks.

## Tests
- `tests/` with pytest: segmenter (abbreviations, cites, math, items, captions, offsets round-trip), anchoring (exact/fuzzy/orphan across edits: insert line above, reword, split, delete sentence), cite insertion (end of sentence with/without existing cite, merge, after span, punctuation, `~`), importer on (synthetic) refengine outputs (counts > 0 per chapter, idempotent), save safety (backup, conflict refusal, atomic write), comments CLI round trip, API smoke tests. All on temp copies of the chapters.
- A browser end-to-end test with Playwright (`uv run --extra e2e`, chromium via `playwright install chromium`; skipped when missing): load chapter, click a sentence, see cards, cite at end, cite after span, skip, edit text above a sentence and check the cards still follow it, save to the temp copy, add a comment and reply via the CLI, see the reply.
