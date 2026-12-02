/** Unit tests of the sidebar view model (feature B): grouping, ordering, focus walk, ticks, selection box. */
import * as assert from "assert";
import type { Suggestion, Unit } from "../../src/api";
import {
  buildView, groupsFor, groupTicked, moveFocus, MS, nextOpen, selectionQuery, selPlain, sortSugg, toggleTick, visibleCards,
} from "../../src/features/sidebarModel";
import { isFromWebview } from "../../src/features/sidebarProtocol";

let nid = 1;
export function sugg(p: Partial<Suggestion>): Suggestion {
  return {
    id: nid++, chapter_file: "02.tex", anchor: "a", anchor_line_hint: 1, span: null, key: "K" + nid, title: "T",
    authors: "A", year: 2020, venue: "V", doi: null, arxiv: null, in_pool: 1, verdict: null, qual: null,
    confidence: null, reasoning: null, quote: null, page: null, quote_check: null, source: "review",
    source_detail: null, status: "open", created: null, updated: null, rec: null, role: null, placeholder: null,
    rank: null, orig_key: null, in_bib: false, staged: false, has_pdf: false, ...p,
  };
}
const unit: Unit = { idx: 3, start: 0, end: 60, line: 9, line_end: 9, section: "Intro", kind: "sentence",
  plain: "Membrane calorimetry measure heating and vibration precisely.", norm: "a", cites: [], words: 7 };

suite("sidebar model", () => {
  test("sort: open before cited before skipped; review before engine; verdict; confidence", () => {
    const a = { s: sugg({ source: "engine" }), map: { u: 3, st: "open" } };
    const b = { s: sugg({ source: "review", verdict: "background" }), map: { u: 3, st: "open" } };
    const c = { s: sugg({ source: "review", verdict: "supports" }), map: { u: 3, st: "open" } };
    const d = { s: sugg({ source: "review" }), map: { u: 3, st: "skipped" } };
    const e = { s: sugg({ source: "review" }), map: { u: 3, st: "cited" } };
    assert.deepStrictEqual([a, b, c, d, e].sort(sortSugg).map((m) => m.s.id), [c, b, a, e, d].map((m) => m.s.id));
  });

  test("groups: whole sentence first, then spans by position; lost spans go to the sentence block", () => {
    const w = { s: sugg({}), map: { u: 3, st: "open" } };
    const g2 = { s: sugg({ span: "vibration" }), map: { u: 3, st: "open", so: true, sp: [39, 48] as [number, number] } };
    const g1 = { s: sugg({ span: "heating" }), map: { u: 3, st: "open", so: true, sp: [28, 35] as [number, number] } };
    const lost = { s: sugg({ span: "gone" }), map: { u: 3, st: "open", so: false } };
    const gs = groupsFor(3, [g2, w, g1, lost]);
    assert.deepStrictEqual(gs.map((g) => g.span), [null, "heating", "vibration"]);
    assert.deepStrictEqual(gs[0].items.map((m) => m.s.id).sort(), [w.s.id, lost.s.id].sort());
    assert.strictEqual(gs[1].id, "3|heating");
  });

  test("visible cards: engine collapsed unless opened or alone; skipped hidden unless shown", () => {
    const r = { s: sugg({}), map: { u: 3, st: "open" } };
    const e = { s: sugg({ source: "engine" }), map: { u: 3, st: "open" } };
    const sk = { s: sugg({}), map: { u: 3, st: "skipped" } };
    const gs = groupsFor(3, [r, e, sk]);
    const ids = (l: MS[]) => l.map((m) => m.s.id);
    assert.deepStrictEqual(ids(visibleCards(gs, { showSkipped: false, openEngine: new Set() })), [r.s.id]);
    assert.deepStrictEqual(ids(visibleCards(gs, { showSkipped: false, openEngine: new Set(["3|"]) })), [r.s.id, e.s.id]);
    assert.deepStrictEqual(ids(visibleCards(gs, { showSkipped: true, openEngine: new Set() })), [r.s.id, sk.s.id]);
    // engine alone in a block: shown expanded
    assert.deepStrictEqual(ids(visibleCards(groupsFor(3, [e]), { showSkipped: false, openEngine: new Set() })), [e.s.id]);
  });

  test("focus walk and next open", () => {
    assert.strictEqual(moveFocus([5, 6, 7], null, 1), 5);
    assert.strictEqual(moveFocus([5, 6, 7], null, -1), 7);
    assert.strictEqual(moveFocus([5, 6, 7], 7, 1), 7);
    assert.strictEqual(moveFocus([5, 6, 7], 6, -1), 5);
    assert.strictEqual(moveFocus([], 6, 1), null);
    const l = [{ s: sugg({}), map: { u: 1, st: "open" } }, { s: sugg({}), map: { u: 1, st: "cited" } },
      { s: sugg({}), map: { u: 1, st: "open" } }];
    assert.strictEqual(nextOpen(l, l[0].s.id), l[2].s.id);
    assert.strictEqual(nextOpen(l, l[2].s.id), l[0].s.id);
    l[0].map.st = "cited";
    assert.strictEqual(nextOpen(l, l[2].s.id), null);
  });

  test("ticks keep order; block ticks are the ticked keys of that block", () => {
    let t: string[] = [];
    t = toggleTick(t, "b");
    t = toggleTick(t, "a");
    t = toggleTick(t, "c");
    t = toggleTick(t, "a");
    assert.deepStrictEqual(t, ["b", "c"]);
    const gs = groupsFor(3, [{ s: sugg({ key: "a" }), map: { u: 3, st: "open" } },
      { s: sugg({ key: "c", span: "heating" }), map: { u: 3, st: "open", so: true, sp: [28, 35] } }]);
    assert.deepStrictEqual(groupTicked(gs[0], ["c", "a"]), ["a"]);
    assert.deepStrictEqual(groupTicked(gs[1], ["c", "a"]), ["c"]);
  });

  test("selection text: >= 2 words, whitespace collapsed; selPlain strips cites and macros", () => {
    assert.strictEqual(selectionQuery("heating"), undefined);
    assert.strictEqual(selectionQuery("  measure\n   heating "), "measure heating");
    assert.strictEqual(selPlain("\\emph{flake} bridges~\\cite{Imbert2005}"), "flake bridges");
  });

  test("buildView: badges, spans, ticks, stats, review notes, selection box", () => {
    const w = { s: sugg({ key: "Whole", in_bib: true, verdict: "supports", confidence: "high", quote: "q", page: 4, has_pdf: true }),
      map: { u: 3, st: "open" } };
    const sp = { s: sugg({ key: "Span", span: "heating", role: "item" }),
      map: { u: 3, st: "open", so: true, sp: [28, 35] as [number, number] } };
    const en = { s: sugg({ key: "Eng", source: "engine" }), map: { u: 3, st: "open" } };
    const sk = { s: sugg({ key: "Sk" }), map: { u: 3, st: "rejected" } };
    const v = buildView({
      file: "02.tex", unitIndex: 3, unit: { ...unit, cites: ["Old", "Nope"] }, anchor: "a", suggestions: [w, sp, en, sk],
      data: { notes: [{ id: 1, suggestion_id: null, chapter_file: "02.tex", anchor: "a", text: "my note", created: "", updated: "" }],
        comments: [], sentence_notes: [{ id: 1, chapter_file: "02.tex", anchor: "a", line_hint: 1, source: "review",
          needs_citation: 1, note: "needs a ref", orig_key: "" }], bib_keys: ["Whole", "Old"] },
      ticked: ["Span", "Whole"], ui: { showSkipped: false, openEngine: new Set() }, focused: sp.s.id,
      selection: { seq: 1, uri: "u", anchor: "a", text: "measure heating", end: { offset: 30, version: 1 }, status: "done", ticked: ["OwnA2023"],
        results: [{ key: "OwnA2023", p_support: 0.85, assessment: "supports", authors: '["X","Y","Z","W"]', passages: [{ text: "p", page: 2 }] }] },
    });
    assert.deepStrictEqual(v.stats, { open: 2, cited: 0, engine: 1, hidden: 1 });
    assert.strictEqual(v.line, 9); // unit.line is already 1-based
    assert.deepStrictEqual(v.cites, [{ key: "Old", inBib: true }, { key: "Nope", inBib: false }]);
    assert.deepStrictEqual(v.spans, [[28, 35]]);
    assert.strictEqual(v.hotSpan, 28);
    assert.deepStrictEqual(v.groups.map((g) => [g.header, g.span, g.ticked]), [["whole", null, ["Whole"]], ["span", "heating", ["Span"]]]);
    const g0 = v.groups[0];
    assert.deepStrictEqual(g0.main.map((c) => c.key), ["Whole"]);
    assert.deepStrictEqual(g0.engine.map((c) => c.key), ["Eng"]);
    assert.strictEqual(g0.engineOpen, false);
    assert.strictEqual(g0.main[0].inBib, true);
    assert.strictEqual(g0.main[0].tick, 2);
    assert.strictEqual(v.groups[1].main[0].tick, 1);
    assert.strictEqual(v.groups[1].main[0].spanOk, true);
    assert.strictEqual(v.reviews[0].needs, false); // the sentence already cites something
    assert.strictEqual(v.notes[0].text, "my note");
    assert.ok(v.selection);
    assert.strictEqual(v.selection!.results[0].pClass, "v-supports");
    assert.strictEqual(v.selection!.results[0].meta, "X et al.");
    assert.strictEqual(v.selection!.results[0].tick, 1);
    assert.strictEqual(v.emptyText, null);
  });

  test("buildView: empty text when every card is handled; selection of another sentence hidden", () => {
    const sk = { s: sugg({}), map: { u: 3, st: "skipped" } };
    const v = buildView({ file: "02.tex", unitIndex: 3, unit, anchor: "a", suggestions: [sk], ticked: [],
      ui: { showSkipped: false, openEngine: new Set() }, focused: null, liveStatus: "off",
      selection: { seq: 1, uri: "u", anchor: "other", text: "x y", end: { offset: 0, version: 1 }, status: "loading", results: [], ticked: [] } });
    assert.match(v.emptyText!, /All suggestions handled/);
    assert.strictEqual(v.selection, null);
  });

  test("protocol guard", () => {
    assert.ok(isFromWebview({ type: "cite", id: 1, where: "end" }));
    assert.ok(!isFromWebview({ type: "evil" }));
    assert.ok(!isFromWebview(null));
  });
});
