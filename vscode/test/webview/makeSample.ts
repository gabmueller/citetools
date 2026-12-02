/**
 * Writes sample render messages for the browser test of the sidebar webview (test/webview/test_sidebar_webview.py),
 * built with the real view model (src/features/sidebarModel.ts) so the sample always matches the protocol.
 *
 *   node out/test/webview/makeSample.js <out.json>
 */
import * as fs from "fs";
import type { Suggestion, Unit } from "../../src/api";
import { buildView, MS, SelLive } from "../../src/features/sidebarModel";
import type { ToWebview } from "../../src/features/sidebarProtocol";

let nid = 100;
function sugg(p: Partial<Suggestion>): Suggestion {
  return {
    id: nid++, chapter_file: "02.tex", anchor: "anchor", anchor_line_hint: 41, span: null, key: "Key", title: null,
    authors: null, year: null, venue: null, doi: null, arxiv: null, in_pool: 1, verdict: null, qual: null,
    confidence: null, reasoning: null, quote: null, page: null, quote_check: null, source: "review",
    source_detail: null, status: "open", created: null, updated: null, rec: null, role: null, placeholder: null,
    rank: null, orig_key: null, in_bib: false, staged: false, has_pdf: false, ...p,
  };
}

const plain = "Suspended graphene bridges conduct heat flow, strain waves and charge carriers with high efficiency and low noise.";
const unit: Unit = { idx: 12, start: 4000, end: 4120, line: 41, line_end: 42, section: "2.1 Thermal transport",
  kind: "sentence", plain, norm: "anchor", cites: ["Hollis2001"], words: 15 };
const at = (s: string): [number, number] => [plain.indexOf(s), plain.indexOf(s) + s.length];

const S: MS[] = [
  { s: sugg({ key: "Ivers2007", title: "Thermal transport in layered crystals: a review", authors: "Ivers, Quent",
    year: 2007, venue: "Synthetic Reviews of Physics", verdict: "supports", confidence: "high", rec: 1, doi: "10.0000/synth.2007.1",
    reasoning: "Review of heat transport in suspended layered crystals and its measurement.",
    quote: "Suspended membranes have been used to measure heat flow, strain waves and carrier transport.",
    page: 3, quote_check: "verbatim", in_bib: true, has_pdf: true }), map: { u: 12, st: "open" } },
  { s: sugg({ key: "Paloma2011", title: "Dilution refrigerators for membrane samples", authors: "Paloma",
    year: 2011, verdict: "background", confidence: "medium", arxiv: "1401.0001", staged: true }), map: { u: 12, st: "open" } },
  { s: sugg({ key: "Hollis2001", title: "Suspended crystal bridges for thermal measurements", authors: "Hollis, Vey",
    year: 2001, venue: "Synthetic Journal of Heat", verdict: "supports", in_bib: true }), map: { u: 12, st: "cited" } },
  { s: sugg({ key: "Engine2020a", title: "An engine candidate", source: "engine", verdict: "engine" }), map: { u: 12, st: "open" } },
  { s: sugg({ key: "Skipped2018", title: "A skipped one", verdict: "differs" }), map: { u: 12, st: "skipped" } },
  { s: sugg({ key: "Okafor2002", span: "heat flow", role: "measured quantity", title: "Heat flow in suspended membranes at low temperature",
    authors: "Okafor, Lund, Moss", year: 2002, venue: "Synthetic Physics A", verdict: "supports", confidence: "high", in_bib: true, has_pdf: true,
    quote: "We have measured the heat flow with a resolution of 1 pW.", page: 2 }), map: { u: 12, st: "open", so: true, sp: at("heat flow") } },
  { s: sugg({ key: "Halvorsen2019", span: "heat flow", title: "Room-temperature conductivity of suspended monolayers",
    authors: "Halvorsen et al.", year: 2019, verdict: "example", confidence: "medium", has_pdf: true, page: 5 }),
  map: { u: 12, st: "open", so: true, sp: at("heat flow") } },
  { s: sugg({ key: "Kettering2012", span: "strain waves", title: "Strain and acoustic branches of suspended membranes",
    year: 2012, verdict: "supports", in_bib: true }), map: { u: 12, st: "open", so: true, sp: at("strain waves") } },
  { s: sugg({ key: "Zeleny2011", span: "charge carriers", title: "Matter-strain couplings in layered crystals",
    year: 2011, placeholder: 1, source: "ideas" }), map: { u: 12, st: "open", so: true, sp: at("charge carriers") } },
  { s: sugg({ key: "Lost2000", span: "a span that is gone", title: "Card whose span is no longer in the sentence" }),
    map: { u: 12, st: "open", so: false } },
];

const data = {
  notes: [{ id: 1, suggestion_id: null, chapter_file: "02.tex", anchor: "anchor", text: "Check whether flexural phonons belong here.", created: "", updated: "" },
    { id: 2, suggestion_id: S[0].s.id, chapter_file: "02.tex", anchor: "anchor", text: "Good overview.", created: "", updated: "" }],
  comments: [{ id: 7, chapter_file: "02.tex", anchor: "anchor", line_hint: 41, span: "heat flow", suggestion_id: null,
    text: "Is there a more recent review of membrane heat transport?", status: "answered", created: "", reply: "See Halvorsen2019 and the 2022 review.",
    reply_by: "claude", replied: "" }],
  sentence_notes: [{ id: 1, chapter_file: "02.tex", anchor: "anchor", line_hint: 41, source: "review", needs_citation: 1,
    note: "Classic claims; cite the review plus one experiment per quantity.", orig_key: "" }],
  bib_keys: ["Ivers2007", "Hollis2001", "Okafor2002", "Kettering2012"],
};

const sel: SelLive = {
  seq: 1, uri: "file:///x/02.tex", anchor: "anchor", text: "conduct heat flow", end: { offset: 4050, version: 1 }, status: "done", mode: "hybrid", judged: true,
  ms: 812, ticked: ["Okafor2002"], results: [
    { key: "Okafor2002", title: "Heat flow in suspended membranes at low temperature", authors: '["Okafor","Lund","Moss"]',
      year: 2002, p_support: 0.91, assessment: "supports", in_bib: true, has_pdf: true,
      passages: [{ text: "We have measured the heat flow through a suspended membrane.", page: 2, kind: "abstract" }] },
    { key: "Brandt2016", title: "Vapour deposition of large single-crystal films",
      authors: '["Brändt","Okoro","Lind","Varga","Sato","Mbeki","Quist","X"]', year: 2016,
      p_support: 0.67, assessment: "partly", match: "author", doi: "10.0000/synth.2016.1",
      passages: [{ text: "Large single-crystal films…", page: 1, kind: "text" }] },
    { key: "Other2020", title: "Unrelated", authors: "Someone", p_support: 0.2, assessment: "unrelated" },
  ],
};

const base = { file: "02.tex", unitIndex: 12, unit, anchor: "anchor", suggestions: S, data, total: 139, liveStatus: "off" };
const msgs: Record<string, ToWebview> = {
  main: { type: "render", keepScroll: false, reveal: null, empty: "", view: buildView({ ...base,
    ticked: ["Halvorsen2019", "Okafor2002", "Paloma2011"], ui: { showSkipped: false, openEngine: new Set() }, focused: S[5].s.id }) },
  skipped: { type: "render", keepScroll: true, reveal: null, empty: "", view: buildView({ ...base,
    ticked: [], ui: { showSkipped: true, openEngine: new Set(["12|"]) }, focused: null }) },
  selection: { type: "render", keepScroll: true, reveal: null, empty: "", view: buildView({ ...base,
    ticked: [], ui: { showSkipped: false, openEngine: new Set() }, focused: null, selection: sel }) },
  loading: { type: "render", keepScroll: true, reveal: null, empty: "", view: buildView({ ...base,
    ticked: [], ui: { showSkipped: false, openEngine: new Set() }, focused: null,
    selection: { ...sel, status: "loading", results: [], ticked: [] } }) },
  empty: { type: "render", keepScroll: false, reveal: null, empty: "citeditor server is not running.", view: null },
};

const out = process.argv[2];
if (!out) throw new Error("usage: makeSample.js <out.json>");
fs.writeFileSync(out, JSON.stringify({ msgs, ids: Object.fromEntries(S.map((m) => [m.s.key, m.s.id])) }, null, 1));
