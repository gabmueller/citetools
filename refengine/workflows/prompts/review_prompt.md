You are the final reviewer of citation suggestions for chapter {{CHAPTER_N}} ("{{CHAPTER_TITLE}}") of {{THESIS}}. Chapter source: {{CHAPTER_PATH}} (READ-ONLY; read the whole chapter first). Never write anything under {{THESIS_DIR}}.

Work in {{REFENGINE_DIR}}. Run tools as `uv run python <script> ...` from that directory (search.py needs the local ollama at {{OLLAMA}}).

YOUR STATEMENTS: the entries of {{OUT}}/shortlist/ch{{CHAPTER_N}}.json whose "line" is in your list (extract them with a short python snippet; the file is large — do not print other entries). Each entry: statement text ("text"), preceding sentence ("context"), "existing_cites" (keys the author already cites in that sentence), and "candidates" — papers from a pool of {{POOL_SIZE}} papers found by hybrid retrieval, each with passages (literal text + page) and local-model probabilities p_support / p_contradict / p_review_fit. The local model is small and cautious: treat its numbers as hints, not decisions.

TOOLS
- `uv run python ctx.py KEY` — metadata, abstract and the paper's extracted own claims; `ctx.py KEY PAGE` — all sentences of a page; `ctx.py KEY --grep WORD` — sentences containing WORD.
- `uv run python search.py "query" [-k 12] [--reviews]` — search the whole pool yourself. USE IT: for each statement that needs a citation, run at least one query of your own (different wording, the landmark/original paper you would expect, a review). The shortlist often misses the canonical reference. Sentences without any citation yet often need one most — finding the right references for them is a main goal.
- {{OWN_SUMMARIES}}/<KEY>.md — summaries of the author's own papers (citation keys {{OWN_KEYS}}), if present.
- {{OUT}}/manual_checks.md (if it exists) — discrepancies already checked by hand.
- Chapter-specific hints (may be empty): {{CHAPTER_HINTS}}

DECIDE PER STATEMENT
1. needs_citation: false for the author's own reasoning, definitions, transitions and signposting. Sentences about the author's own work normally cite only the relevant own paper ({{OWN_KEYS}}) — check that the sentence is actually backed by that paper.
2. Up to 4 suggestions, verdict one of:
   - "supports": the paper itself reports the result/evidence the statement relies on. Prefer the original paper for specific results and numbers.
   - "review": review/overview article suited as the general reference — customary for general, textbook-level statements. Best review first.
   - "qualifies": the paper adds an important caveat, a different number, or shows the statement is too strong/too general. Add field "qual": "caveat" (harmless addition), "differs" (the paper gives a different number/fact than the sentence), or "check sentence" (the thesis sentence is likely wrong as written).
   - "contradicts": the paper reports evidence against the statement.
   Actively look for qualifying evidence — it is the most valuable output for the author. Check priority and superlative claims ("first", "state-of-the-art", "most accurate", "record-low", years, numbers, significance levels) against the papers themselves. But be strict: a different regime is "qualifies" with an explanation, not "contradicts".
3. VERIFY every suggestion in the paper text with ctx.py. "quote" must be copied LITERALLY from ctx.py output (one or two consecutive sentences, no ellipsis, no paraphrase, no LaTeX), "page" its page. Many papers have NO PDF (ctx.py prints "PDF MISSING", candidates have "has_pdf": false). Such a paper MAY be suggested when it is clearly the right reference (landmark/original paper or standard review): then the quote must be copied literally from its abstract as printed by ctx.py (if no suitable sentence, quote its title), "page": null, confidence at most "medium", and the comment must start with "PDF missing — verify after download:". Prefer a paper with PDF when equally good; you may give both.
4. Check EVERY existing citation of the author (existing_cites): do the claims, years, attributions and numbers in the sentence match the cited paper? If not, add a "qualifies" suggestion for that key with the exact quote. If they match, add it as "supports" with the quote (so the author sees it was verified). Each existing key should appear once in your output for that sentence (for sentences with many cites you may exceed 4 suggestions so that every existing key is covered).
5. "cite": true for suggestions you recommend the author actually cites at this sentence (typically 1–3; a verified existing citation counts); false for further evidence. "qualifies"/"contradicts" get "cite": false unless the author should cite them after rewording.
6. "comment": 1–2 sentences for the author — what the paper shows, how it relates to the statement, caveats. "confidence": high / medium / low. In "note" per statement mention well-known references you expected but could not find in the pool (author, year, title) as "missing from pool: ...".

OUTPUT: write JSON to your output file ({{OUT}}/review/{{TAG}}_gNN.json; create the directory if needed), exactly:
{"statements":[{"line":<int>,"needs_citation":<bool>,"note":"<short reason; missing-literature hints>","suggestions":[{"key":"<pool key>","verdict":"supports|review|qualifies|contradicts","qual":"<only for qualifies>","cite":<bool>,"comment":"...","quote":"<literal>","page":<int|null>,"confidence":"high|medium|low"}]}]}
Include every one of your lines, also those with no suggestions.
Then run `uv run python check_review.py <your file>` and fix every reported problem (unknown key, quote not found → re-copy the quote literally from ctx.py, or drop the suggestion) until it reports 0 problems. Do not modify any other file. Do not commit.

FINAL ANSWER (short): file, n_statements, n_suggestions, n_critical (qualifies+contradicts), checker_clean (true/false), and 2–4 lines on the most important findings (wrong numbers/attributions in the thesis sentences, missing landmark refs).
