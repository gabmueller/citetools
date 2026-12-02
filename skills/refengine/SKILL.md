---
name: refengine
description: Find, download and match literature to thesis text with the reference engine refengine (paper pool, PDFs, local claim extraction, hybrid search, local JevK5 judge, Claude review, citation table). Use when the user asks for citations/references for a chapter or statement, wants to check statements against literature, add papers or PDFs (Zotero, manual downloads) to the pool, search the pool, or says "resume refengine".
---

# refengine — citation support for a LaTeX thesis

Engine: `<citetools>/refengine/` (the citetools repository; this skill lives in `<citetools>/skills/refengine/`).
Run everything from that directory with `uv run python <script>`. Read `README.md` there first; if the user keeps a
resume/status note in their notes repository, read it too.

Configuration: one TOML file (`$CITETOOLS_CONFIG` or `<citetools>/citetools.toml`, template
`citetools.example.toml`) names the thesis (`paths.thesis`, chapters dir, bib, own-papers bib), the chapters
(`[chapters.N]` file/title/topic), the content directories (`paths.refengine_data`, `paths.refengine_out`, topics file,
seed lists) and the local models. Print the effective paths: `uv run python citetools_config.py --paths` (repo root).
Below, `data/` and `out/` mean `paths.refengine_data` and `paths.refengine_out`.
Workspace rules still apply: the thesis is read-only unless the user asks for a specific change; follow the
workspace's CLAUDE.md for where output and AI-use logs go.

## What exists

| stage | script | purpose |
|---|---|---|
| seeds | `s1_seed_core.py`, `s1_seed_search.py` | own papers (`paths.own_bib`, keys kept) + their references, the thesis bib, memory list (`--memory-file=seeds_*.json` in `paths.seeds_dir`, verified against OpenAlex/S2 — unverifiable entries are dropped, never invented), topic searches (`paths.topics`, `data/extra_queries.json`) |
| expand | `s2_expand.py fetch_oc\|score\|select\|select_chapter` | citation graph (OpenCitations by DOI) → graph pre-filter → metadata (S2 batch) → relevance = 0.5 dense + 0.25 TF-IDF + 0.25 graph → select `--target` papers; never deselects |
| PDFs | `s3_download.py`, `s3b_arxiv_lookup.py`, `s3c_zotero.py`, `s3d_rescue.py` | published OA version → arXiv → `out/missing_pdfs.csv`; arXiv title lookup; match the user's Zotero library (a copy of `zotero.sqlite` + storage, `paths.zotero_*`); rescue pass for papers without PDF |
| text | `s4_text.py` | PyMuPDF → sentences with page, section, `has_cite`, `cand` (candidate own-result sentence) in `data/text.sqlite` |
| claims | `s5_claims.py` | `ollama.generate_model` picks the paper's own claims **by sentence id**; the quote is taken mechanically from the PDF text |
| index | `s6_index.py [--all]` | `ollama.embed_model` vectors + FTS5/BM25 over claims and sentences (`--all`: every citation-free sentence) |
| match | `s7_match.py` | chapter sentences (with line numbers) → hybrid retrieval (RRF of dense, BM25 over units, and a literal FTS over **all** sentences incl. numbers) → best in-paper literal sentences → JevK5 yes/no judgments (cached in `data/judge.sqlite`) → `out/shortlist/ch<N>.json`; papers the author already cites in the sentence are always candidates |
| review | `workflows/review.js` + `workflow_args.py` | Workflow: Opus decides per statement group, second Opus pass challenges contradicts/qualifies, `check_review.py` verifies quotes. Args: `REFENGINE_CHAPTER=N uv run python workflow_args.py --tag chNfinal --groups '[[…],[…]]'`. Prompt templates for Agent-tool rounds: `workflows/prompts/*.md`, rendered with `workflow_args.py --prompt FILE --tag …` |
| report | `s9_report.py <tag>`, `s9b_pdf.py`, `verify_quotes.py`, `s9c_bib.py` | `out/ch<N>_citations.{md,html,csv}`, `out/ch<N>_candidates.bib`; drops suggestions whose quote is not found in the PDF text; PDF version (`uv run --extra report`); independent quote check with `pdftotext`; BibTeX for the thesis bib |
| follow-up | `s1b_recent.py`, `s8_diff.py OLD NEW TAG [thr]`, review workflow with `args.baseline` | recency pass (S2, year filter); list sentences whose shortlist gained new strong candidates; re-review them with the earlier result as baseline |
| helpers | `drive.py status\|pool\|process\|index-all\|match`, `ctx.py KEY [PAGE\|--grep W]`, `search.py "query" [--reviews]`, `check_review.py FILE`, `audit_pdfs.py` | time-boxed driver; paper context; pool search; quote checker; PDF-to-record audit |

Keys: citation key = PDF file name (`data/pdf/<key>.pdf`); thesis bib keys are reused; own papers keep their bib keys
(`own_papers.keys`). State: `data/refpool.sqlite` (papers, origins, edges, kv checkpoints), `data/text.sqlite`
(sentences, claims, units, vec), `data/judge.sqlite` (judge cache).
Chapter selection: `REFENGINE_CHAPTER=N` (default `refengine.default_chapter`); the chapter must be in `[chapters]`.

## How to run a job

1. `uv run python drive.py status` — every stage is idempotent and resumes from checkpoints.
2. Mechanical stages (pool, download, text, claims, index, match) are **scripts in a background Bash job** — no agents
   needed. Use a long timeout and, in a sandbox, a generous allowed-domains list (publisher/repository hosts and the
   ollama host).
3. Judgement stages use agents: Opus for the citation review, cheaper models only for mechanical checking. Stay in the
   loop between stages: inspect the selection, run a small pilot review, read the output, then run the full round.
4. New chapter N: add `[chapters.N]` to the config, topics with `"chapter": N`, optional `seeds_memory_chN.json`;
   `uv run python s1_seed_search.py --memory-file=seeds_memory_chN.json`; `REFENGINE_CHAPTER=N uv run python
   s2_expand.py select_chapter --target 700`; download/process/index (`drive.py process`, `drive.py index-all`);
   `REFENGINE_CHAPTER=N uv run python s7_match.py`; review workflow; `REFENGINE_CHAPTER=N uv run python s9_report.py
   chNfinal`; `REFENGINE_CHAPTER=N uv run --extra report python s9b_pdf.py`.
5. New PDFs from the user: drop as `data/manual_inbox/<key>.pdf` (names in `out/missing_pdfs.csv`) or rerun
   `s3c_zotero.py --keep-existing`, then `drive.py process`.

## Local models (ollama, `ollama.url`, default 127.0.0.1:11434)

- `jevk5:4b-v0.3` — decision model: raw prompt, empty think block, read option-letter logprobs, T=1.22 (see
  `llm.py:jevk5_decide`). ~0.2 s per decision. Cautious; use binary yes/no questions and treat it as a filter, not a verdict.
- `qwen3:4b` — claim extraction with JSON schema (`format`), ~10 s per paper. Ollama serialises requests: parallel
  clients give **no** speed-up.
- `qwen3-embedding:0.6b` — 1024-d embeddings, ~55 texts/s; queries use an instruction prefix (`QUERY_INSTR`).

## Lessons learned (from a full run on a physics thesis)

- **APIs.** OpenAlex without key shares a tiny daily budget per IP (429 with `Retry-After` of hours) — use
  `OPENALEX_API_KEY` from the `.env` file (search ≈ 10 credits, 10 000/day). A Semantic Scholar key may be rejected
  (403); S2 works unauthenticated but slowly — use only the **batch** endpoint (≤400 ids/call) and title match.
  OpenCitations gives references/citations by DOI for free and fast. Keep credentials out of the HTTP cache key (`lib.Http`).
- **Forward citations explode.** 1 700 seeds → 268 000 DOIs. Filter by graph weight (linked to ≥2 seeds, own papers
  weight 3) *before* fetching metadata; cap candidates (`REFENGINE_MAX_CAND`).
- **PDF availability.** arXiv is reliable (1 req/s). Publisher OA works for Springer/Nature/MDPI/HAL; some publishers
  refuse scripted downloads → arXiv fallback. Roughly a third of a physics pool (older, paywalled) has neither →
  Zotero library and manual list.
- **Git LFS.** If PDFs in a notes repository are LFS-tracked, 132-byte "corrupted" PDFs are LFS pointers →
  `git lfs checkout`. Keep engine PDFs in the gitignored data dir.
- **Quotes must be mechanical.** Let models return sentence ids, not text; verify every reviewer quote against the PDF
  text (`check_review.py`) and drop what is not found.
- **Text extraction.** Use PyMuPDF `dict` blocks and skip rotated lines (arXiv sidebar); detect bracket, author-year
  and superscript citations to separate cited statements from own results.
- **Sandbox.** Sandbox settings are fixed at session start. Inside it: no `nohup`, no process pools (use threads),
  unknown hosts must be allowed per command. `python -I` breaks local imports — fine to omit for these scripts.
- **Background sessions.** Session-only crons/workflows die with the session; persistence comes from `data/`
  checkpoints and a resume note.
- **Model choice.** Orchestrate with the session model, run scripts for everything mechanical, Opus for citation
  decisions, never let review agents silently inherit an expensive session model — set `model` explicitly in workflow scripts.
- **Verify subagent findings.** Summaries of the own papers flagged discrepancies that were wrong on re-check. Check
  numbers in the PDF before reporting them to the user.
- **Candidate sentences are not enough.** Sentences carrying the decisive number often have no "we show" cue. A literal
  full-text index over all sentences (cheap, no embeddings) fixed retrieval for numeric statements; keep numbers and
  short unit tokens in the query.
- **Papers without PDF.** ~40 % of the pool had no downloadable PDF. Index their abstracts (`kind='abstract'`), let
  reviewers suggest them with an abstract quote marked "PDF missing", and order `missing_pdfs.csv` by what the table
  actually needs.
- **arXiv title search.** AND-queries over all title words fail on stop words ("for", "of"); drop them, then fall back
  to the 4 longest words; fetch ≥25 results and fuzzy-match the title.
- **JevK5 as filter only.** Its P(contradicts) was high for almost every on-topic passage; P(supports) was useful for
  ranking passages. Never show its numbers as verdicts.
- **Review workflow numbers (one chapter, 117 sentences).** 14 groups of 7–11 sentences, Opus review + Opus challenge:
  28 agents, ~2.2 M subagent tokens, ~8 min wall-clock; pilot of 16 sentences first (~0.45 M tokens). The challenge
  pass downgraded 19 of 71 critical verdicts — worth keeping. All "contradicts" verdicts ended as "qualifies".
- **Independent verification.** After `check_review.py` (PyMuPDF text), re-check quotes with `pdftotext`
  (`verify_quotes.py`): formula-heavy sentences are the usual misses — flag them for manual checking instead of dropping.
- **SQLite locking.** Long write transactions (index sync, embedding batches) block other stages for minutes: commit
  per batch and keep caches in separate files.
- **Time zone.** If the machine clock is in another zone than the user, set `thesis.timezone` in the config (log times).
- **Throughput (24 GB Apple-silicon desktop).** Claims ~10 s/paper but only ~250/h when index and matching share
  ollama; embeddings ~55 texts/s; full match of ~120 sentences ~35 min (JevK5 ~9 000 decisions). Plan a night for
  2 000 papers; deliver from candidate sentences + literal index first, finish claims later.
- **Incremental re-review.** After growing the index almost every sentence gains "new" candidates; JevK5 scores do not
  separate them well. Re-review a bounded subset with the previous result as baseline and require `changed`/`change_note`.
- **Physics catches come from reading, not retrieval.** The most useful output were "qualifies" rows (wrong exponent
  sign, regime mismatches, model-inferred vs measured numbers). Keep the challenge pass and ask reviewers explicitly to
  check the author's existing citations.
- **Several chapters.** Everything chapter-specific hangs on `REFENGINE_CHAPTER` (tex file, shortlist, report prefix,
  scoring targets); the pool, PDFs, claims and index are shared. A second chapter cost ~4 h wall-clock (700 extra
  papers), dominated by local claim extraction and embedding. Lines with several sentences are split into statements
  `line.01, line.02, ...`.
- **Ordered pools hide hangs.** `ProcessPoolExecutor.map` returns in order: one slow PDF plus a time box meant zero
  progress. Use `as_completed`, commit per result, and give up on a file after two unfinished attempts.
- **What reviewers catch.** Priority and superlative claims ("first", "by an order of magnitude") checked against the
  cited papers themselves, plus terminology. Always ask reviewers to verify the author's existing citations.
- **Wrong PDFs happen.** Metadata links (OpenAlex/S2 arXiv ids), fuzzy arXiv title lookups and Zotero title matches
  attached PDFs of *other* papers with near-identical titles. A title check does not catch this; require an author
  surname in the PDF (`audit_pdfs.pdf_matches`, enforced in `s3_download.py` and `s3c_zotero.py`; run
  `uv run python audit_pdfs.py` after bulk downloads). Rejected files go to `data/pdf_rejected/`.
- **Replacing a PDF** (e.g. arXiv → published): put it as `data/pdf/<key>.pdf`, delete the paper's rows in
  `text_done/sentences/claims_done/claims`, rerun `s4_text.py --keys`, `s5_claims.py --keys`, `s6_index.py --all`,
  then re-check every review row citing the key (`check_review.py`); requote the ones not found and rerun
  `s9_report.py`, `verify_quotes.py`, `s9b_pdf.py` for each chapter.
- **"qualifies" needs sub-labels.** Rows carry `qual`: caveat / differs / check sentence; ask reviewers for it directly.
- **Compare with the live tex.** The author edits while the engine runs: `s9_report.py` matches each reviewed sentence
  to the current file by text (rapidfuzz), shows current line numbers, and marks keys already cited. Rerun
  `s9_report.py` + `s9b_pdf.py` whenever the chapter changed; no new matching needed.
- **Bibliography export.** `s9c_bib.py 2 3 [--append]` builds entries from doi.org (publisher records) / the arXiv API
  and appends new keys to the thesis bib (only on explicit request). Per-paper corrections go to `bib_fixes`
  (config table or JSON file). Check theses (type, school), formula titles and records without DOI by hand; validate
  with `biber --tool` on a copy outside the thesis folder.
