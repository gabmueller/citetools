export const meta = {
  name: 'refengine-review',
  description: 'Claude review of chapter citation shortlists: Opus decides per statement, skeptic re-checks contradictions, quotes verified mechanically',
  phases: [
    { title: 'Review', detail: 'Opus 5.5: decide citations per group of statements, verify quotes', model: 'opus' },
    { title: 'Challenge', detail: 'Opus 5.5 skeptic: re-check contradicts/qualifies verdicts and existing-citation checks', model: 'opus' },
  ],
}

// args: build them from the config with
//   REFENGINE_CHAPTER=N uv run python workflow_args.py --tag chNfinal --groups '[[12,13,15],[20,21]]' [--baseline TAG]
// { tag, groups: [[line,...], ...], dir, out, thesis: {description, affiliation, field, caveat_examples, regime_examples}, hosts,
//   chapter: {n, title, path, topic, hints}, own: {keys, summaries, section}, pool_size, baseline? }
for (const k of ['tag', 'groups', 'dir', 'out', 'chapter']) {
  if (!args[k]) throw new Error(`missing args.${k}: generate the args with workflow_args.py`)
}
const DIR = args.dir
const OUTD = args.out
const HOSTS = JSON.stringify(args.hosts || ['127.0.0.1:11434'])
const TAG = args.tag
const CHN = args.chapter.n
const CHT = args.chapter.title || `Chapter ${CHN}`
const CHPATH = args.chapter.path
const CHTOPIC = args.chapter.topic || ''
const TH = args.thesis || {}
const THESIS = `${TH.description || 'a PhD thesis'} (${TH.affiliation ? TH.affiliation + '; ' : ''}${CHTOPIC})`
const FIELD = TH.field || 'physics'
const OWN = (args.own && args.own.keys) || []
const OWNR = OWN.length ? (OWN.length > 1 ? `${OWN[0]}–${OWN[OWN.length - 1]}` : OWN[0]) : ''
const OWN_TOOL = OWN.length ? `\n- ${args.own.summaries}/${OWN[0]}.md${OWN.length > 1 ? ` … ${OWN[OWN.length - 1]}.md` : ''} — summaries of the author's own papers (citation keys ${OWNR}).` : ''
const OWN_WHERE = args.own && args.own.section ? `Sentences in the "${args.own.section}" section` : `Sentences describing the author's own work`
const OWN_RULE = OWN.length ? ` ${OWN_WHERE} normally cite only the relevant own paper (${OWNR}, see the own summaries) — check that the sentence is actually backed by that paper.` : ''
const HINTS = args.chapter.hints ? `\n- ${args.chapter.hints}` : ''
const POOL = args.pool_size || 2000
const CAVEATS = TH.caveat_examples || 'regime, conditions, method'
const REGIME = TH.regime_examples || 'experimental conditions, sample or system, method'
const SHORT = `${OUTD}/shortlist/ch${CHN}.json`
const OUT = {
  type: 'object',
  properties: {
    file: { type: 'string' }, n_statements: { type: 'integer' }, n_suggestions: { type: 'integer' },
    n_critical: { type: 'integer', description: 'number of suggestions with verdict contradicts or qualifies' },
    checker_clean: { type: 'boolean', description: 'check_review.py reported 0 problems on the final file' },
    notes: { type: 'string' },
  },
  required: ['file', 'n_statements', 'n_suggestions', 'n_critical', 'checker_clean'],
}

const reviewPrompt = (g, file) => `You are the final reviewer of citation suggestions for chapter ${CHN} ("${CHT}") of ${THESIS}. Chapter source: ${CHPATH} (read-only; read the whole chapter first, it is short).

Work in ${DIR}. Run tools as \`uv run python <script> ...\` from that directory, with allowed_domains ${HOSTS} (local ollama, needed by search.py).

YOUR STATEMENTS: the entries of ${SHORT} whose "line" is in ${JSON.stringify(g)} (extract them with a short python snippet; the file is large — do not print other entries). Each entry: statement text ("text"), preceding sentence ("context"), "existing_cites" (keys the author already cites in that sentence), and "candidates" — papers from a pool of ~${POOL} papers found by hybrid retrieval, each with passages (literal text + page) and local-model probabilities p_support / p_contradict / p_review_fit. The local model is small and cautious: treat its numbers as hints, not decisions. The pool is processed in order of relevance and may still be incomplete.

TOOLS
- \`uv run python ctx.py KEY\` — metadata, abstract and the paper's extracted own claims; \`ctx.py KEY PAGE\` — all sentences of a page; \`ctx.py KEY --grep WORD\` — sentences containing WORD.
- \`uv run python search.py "query" [-k 12] [--reviews]\` — search the whole pool yourself. USE IT: for each statement that needs a citation, run at least one query of your own (different wording, the landmark/original paper you would expect, a review). The shortlist often misses the canonical reference.${OWN_TOOL}
- ${OUTD}/manual_checks.md (if it exists) — discrepancies between chapter and sources already checked by hand.${HINTS}

DECIDE PER STATEMENT
1. needs_citation: false for the author's own reasoning, definitions, transitions and signposting.${OWN_RULE}
2. Up to 4 suggestions, verdict one of:
   - "supports": the paper itself reports the result/evidence the statement relies on. Prefer the original paper for specific results and numbers.
   - "review": review/overview/textbook-like article suited as the general reference — the customary choice for general, textbook-level statements. Put the best review first.
   - "qualifies": the paper adds an important caveat, a different number, or shows the statement is too strong/too general.
   - "contradicts": the paper reports evidence against the statement.
   Actively look for qualifying/contradicting evidence — it is the most valuable output for the author. But be strict: a different experimental regime is a "qualifies" with an explanation, not a "contradicts".
3. VERIFY every suggestion in the paper text with ctx.py. "quote" must be copied LITERALLY from ctx.py output (one or two consecutive sentences, no ellipsis, no paraphrase, no LaTeX), "page" its page. About 40% of the pool has NO PDF yet (paywalled; ctx.py prints "PDF MISSING", shortlist candidates have "has_pdf": false). The author will obtain missing PDFs later, so such a paper MAY be suggested when it is clearly the right reference (typically the landmark/original paper or standard review): then the quote must be copied literally from its abstract as printed by ctx.py (if the abstract does not contain a suitable sentence, quote its title), "page": null, confidence at most "medium", and the comment must start with "PDF missing — verify after download:". Prefer a paper with PDF when one supports the statement equally well; you may give both.
4. Check the author's existing citations (existing_cites): do the numbers and claims in the sentence match the cited paper? If not, add a "qualifies" suggestion for that key with the exact quote. If they match, add it as "supports" with the quote (so the author sees it was verified).
5. "cite": true for the suggestions you recommend the author actually cites at this sentence (typically 1–3: the best original paper(s) and/or the best review; a verified existing citation of the author counts); false for further evidence. Suggestions with verdict "qualifies"/"contradicts" get "cite": false unless the author should cite them after rewording.
6. "comment": 1–2 sentences for the author — what the paper shows, how it relates to the statement, caveats (${CAVEATS}). "confidence": high / medium / low.

${args.baseline ? `BASELINE: a previous review round exists. Read the entries for your lines in ${OUTD}/review/${args.baseline}_g*.json (python snippet over all those files). The index has since grown ~5x (all sentences of all PDFs are now embedded) and the shortlist changed. Treat the previous suggestions as the baseline: KEEP every previous suggestion (same key, verdict, quote, page, cite flag, challenged flag) unless you find it wrong; ADD or REPLACE only where a candidate that is new in the shortlist (or found with search.py) is clearly better or adds a qualifying/contradicting aspect. Your output must be the complete updated set per line (max 5 suggestions). Add to every statement "changed": true|false and, if true, "change_note": "<what was added/replaced/removed and why>".

` : ''}OUTPUT: write JSON to ${file} (create ${OUTD}/review/ if needed), exactly:
{"statements":[{"line":<int>,"needs_citation":<bool>,"note":"<short reason; missing-literature hints>","suggestions":[{"key":"<pool key>","verdict":"supports|review|qualifies|contradicts","cite":<bool>,"comment":"...","quote":"<literal>","page":<int>,"confidence":"high|medium|low"}]}]}
Include every one of your lines, also those with no suggestions.
Then run \`uv run python check_review.py ${file}\` and fix every reported problem (unknown key, quote not found → re-copy the quote literally from ctx.py, or drop the suggestion) until it reports 0 problems. Do not modify any other file. Do not commit.`

const challengePrompt = (g, file) => `You are a skeptical second reviewer for citation suggestions on chapter ${CHN} of a ${FIELD} PhD thesis (${CHTOPIC}). Chapter: ${CHPATH} (read-only). Work in ${DIR}; tools: \`uv run python ctx.py KEY\`, \`ctx.py KEY PAGE\`, \`ctx.py KEY --grep WORD\` (allowed_domains ${HOSTS}).

File to audit: ${file} (statements at chapter lines ${JSON.stringify(g)}).
Audit ONLY the suggestions with verdict "contradicts" or "qualifies", and every suggestion with confidence "low". For each one, try to refute it: read the quoted page and its surroundings in the paper (ctx.py KEY PAGE), read the thesis sentence and its context in the chapter, and decide whether the verdict really holds — same quantity? same regime (${REGIME})? is the thesis sentence actually claiming what the comment says it claims? Is the paper's statement its own result?
Then edit the file in place:
- verdict holds → keep; sharpen the comment so the author sees exactly what differs (numbers with units);
- verdict too strong → downgrade ("contradicts" → "qualifies", or "qualifies" → "supports"), fix the comment;
- wrong/irrelevant → delete the suggestion.
Add to each audited suggestion the field "challenged": "kept" | "downgraded" (deleted ones just disappear). Keep the JSON shape otherwise unchanged (including the "cite" flags, unless you downgrade/upgrade a verdict: then set "cite" accordingly); quotes must stay literal. Finally run \`uv run python check_review.py ${file}\` and fix problems until it reports 0. Do not modify any other file. Do not commit.`

const results = await pipeline(
  args.groups,
  (g, _g, i) => {
    const file = `${OUTD}/review/${TAG}_g${String(i + 1).padStart(2, '0')}.json`
    return agent(reviewPrompt(g, file), { label: `review ${TAG} g${i + 1} (lines ${g[0]}–${g[g.length - 1]})`, phase: 'Review', schema: OUT, model: 'opus' })
  },
  (r, g, i) => {
    if (!r) return null
    if (!r.n_critical) return r
    const file = `${OUTD}/review/${TAG}_g${String(i + 1).padStart(2, '0')}.json`
    return agent(challengePrompt(g, file), { label: `challenge ${TAG} g${i + 1}`, phase: 'Challenge', schema: OUT, model: 'opus' })
  },
)
const ok = results.filter(Boolean)
log(`${TAG}: ${ok.length}/${args.groups.length} groups; ${ok.reduce((a, r) => a + r.n_suggestions, 0)} suggestions, ${ok.reduce((a, r) => a + r.n_critical, 0)} critical; unclean: ${ok.filter(r => !r.checker_clean).map(r => r.file).join(', ') || 'none'}`)
return { tag: TAG, groups: args.groups.length, done: ok.length, failed: results.map((r, i) => r ? null : i + 1).filter(Boolean), results: ok }
