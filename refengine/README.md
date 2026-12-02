# refengine — citation support engine for a LaTeX thesis

Builds a paper pool around a thesis, downloads and reads the PDFs, matches every sentence of a chapter against the
pool with local models, and lets Claude review the shortlist into a citation table with literal, checked quotes.

All paths come from the shared config (`../citetools.toml` or `$CITETOOLS_CONFIG`, template
`../citetools.example.toml`). State lives in `paths.refengine_data` (`refpool.sqlite`, `text.sqlite`, PDFs in
`pdf/<key>.pdf`, caches, logs); outputs in `paths.refengine_out`. Keep the two directories next to each other
(the Markdown table links PDFs as `../data/pdf/…`). The current chapter is `REFENGINE_CHAPTER=N` (default
`refengine.default_chapter`); `N` must be in the `[chapters]` table.

| stage | script | what |
|---|---|---|
| 1a | `s1_seed_core.py` | own papers (`paths.own_bib`), their references, the thesis bib (`paths.bib`) |
| 1b | `s1_seed_search.py [--memory-file=F]` | memory seeds (verified against OpenAlex) + topic searches (`paths.topics`, see `../examples/`) |
| 2 | `s2_expand.py fetch_oc/score/select/select_chapter` | one-hop references + citing papers, relevance ranking, pool of ~2000 |
| 3 | `s3_download.py` (+ `s3b`, `s3c_zotero`, `s3d`) | PDFs: own local copies → arXiv → OpenAlex OA → Unpaywall; else `out/…missing_pdfs.csv` |
| 4 | `s4_text.py` | PDF → sentences with page, section, citation flag, candidate flag |
| 5 | `s5_claims.py` | local qwen3 picks each paper's own claims by sentence id (quotes are mechanical) |
| 6 | `s6_index.py` | qwen3-embedding vectors + SQLite FTS5 (BM25) over claims and sentences |
| 7 | `s7_match.py` | chapter statements → hybrid retrieval → JevK5 local judge → `out/shortlist/ch<N>.json` |
| 8 | Claude review | `workflows/review.js` (args from `workflow_args.py`), or `workflows/prompts/*.md` with the Agent tool |
| 9 | `s9_report.py <tag>` | `out/ch<N>_citations.html/.csv/.md`, `out/ch<N>_candidates.bib`; `s9b_pdf.py` (PDF), `verify_quotes.py`, `s9c_bib.py` (BibTeX) |

`drive.py status|pool|process|index-all|match` runs time-boxed chunks; every stage is idempotent and resumable.
Helpers: `ctx.py KEY [PAGE|--grep W]`, `search.py "query"`, `check_review.py FILE`, `audit_pdfs.py`.

Manual PDFs: save as `<refengine data>/manual_inbox/<key>.pdf` (names in the missing-PDF list), then rerun stages 3–7.
Optional `.env` (`paths.env_files`): `OPENALEX_API_KEY`, `SEMANTIC_SCHOLAR_API_KEY`, `CONTACT_EMAIL` (Unpaywall /
OpenAlex polite pool). Smoke test of the local models: `uv run python tests/t_jevk5.py`.

Run every script from this directory: `uv run python <script> ...` (the uv project is the repository root).
More detail, including lessons learned, in `../skills/refengine/SKILL.md`.
