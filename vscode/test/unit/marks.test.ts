import * as assert from "assert";
import type { DataResponse, SegmentResponse, Suggestion, Unit } from "../../src/api";
import { compareSuggestions, lineMarks, nextOpenUnit, openSuggestions, shortSpan, unitAt, unitStates }
  from "../../src/features/marks/model";

function unit(idx: number, start: number, end: number, line: number, cites: string[] = []): Unit {
  return { idx, start, end, line, line_end: line, section: "", kind: "sentence", plain: `u${idx}`, norm: `u${idx}`,
    cites, words: 3 };
}
let nextId = 1;
function sugg(p: Partial<Suggestion>): Suggestion {
  return { id: nextId++, chapter_file: "x.tex", anchor: "", anchor_line_hint: null, span: null, key: "K", title: null,
    authors: null, year: null, venue: null, doi: null, arxiv: null, in_pool: null, verdict: null, qual: null,
    confidence: null, reasoning: null, quote: null, page: null, quote_check: null, source: "review",
    source_detail: null, status: "open", created: null, updated: null, rec: null, role: null, placeholder: null,
    rank: null, orig_key: null, in_bib: true, staged: false, has_pdf: false, ...p };
}

// text "u0. u1. u2.\nu3. u4." -> units 0..2 on line 0, 3..4 on line 1
// unit.line is 1-based (as the server sends it); lineOf gives the 0-based editor line
const units = [unit(0, 0, 3, 1), unit(1, 4, 7, 1, ["Old"]), unit(2, 8, 11, 1), unit(3, 12, 15, 2), unit(4, 16, 19, 2)];
const lineOf = (p: number) => (p >= 12 ? 1 : 0);

function fixture() {
  const ss = [
    sugg({ key: "A", source: "engine" }), // u0: engine only
    sugg({ key: "Old", source: "review" }), // u1: key already cited -> st cited
    sugg({ key: "B", source: "ideas", status: "skipped" }), // u2: handled
    sugg({ key: "C", source: "engine" }), // u3: engine, but also an open review below
    sugg({ key: "D", source: "review", verdict: "supports" }),
    sugg({ key: "D", source: "ideas" }), // duplicate key on u3
    sugg({ key: "E", source: "review", status: "rejected" }),
  ];
  const u = [0, 1, 2, 3, 3, 3, 3];
  const seg: SegmentResponse = {
    units, anchors: { u0: 0, u1: 1, u2: 2, u3: 3, u4: 4, gone: null }, feedback: {}, fuzzy: [], version: 1,
    live: { status: "off", queue: 0, done: 0, busy: false, error: "" },
    suggestions: Object.fromEntries(ss.map((s, k) => [String(s.id),
      { u: u[k], st: s.key === "Old" ? "cited" : s.status }])),
  };
  const data: DataResponse = {
    version: 1, suggestions: ss, notes: [], feedback: [], bib_keys: [],
    comments: [{ id: 1, chapter_file: "x.tex", anchor: "u4", line_hint: null, span: null, suggestion_id: null,
      text: "?", status: "open", created: "", reply: null, reply_by: null, replied: null }],
    sentence_notes: [
      { id: 1, chapter_file: "x.tex", anchor: "u4", line_hint: null, source: "review", needs_citation: 1, note: "", orig_key: "" },
      { id: 2, chapter_file: "x.tex", anchor: "u1", line_hint: null, source: "review", needs_citation: 1, note: "", orig_key: "" },
    ],
  };
  return { seg, data };
}

suite("marks model", () => {
  test("unit states follow the web UI (open > needs > engine > done)", () => {
    const { seg, data } = fixture();
    const st = unitStates(seg, data);
    assert.deepStrictEqual(st.map((s) => s.mark), ["engine", "done", "done", "open", "needs"]);
    assert.strictEqual(st[3].open, 2);
    assert.strictEqual(st[3].engineOpen, 1);
    assert.strictEqual(st[1].needs, false, "needs is off once the sentence has a \\cite");
    assert.strictEqual(st[4].comments, 1);
  });

  test("one gutter mark per line, highest rank wins", () => {
    const { seg, data } = fixture();
    const lm = lineMarks(units, unitStates(seg, data));
    assert.deepStrictEqual(lm.map((m) => [m.line, m.mark, m.open]), [[1, "engine", 0], [2, "open", 2]]);
    assert.deepStrictEqual(lm[1].units, [3, 4]);
  });

  test("open suggestions in card order, one per key", () => {
    const { seg, data } = fixture();
    const o = openSuggestions(seg, data, 3);
    assert.deepStrictEqual(o.map((s) => `${s.key}/${s.source}`), ["D/review", "C/engine"]);
    const sorted = [...data.suggestions].sort(compareSuggestions(seg));
    assert.strictEqual(sorted[sorted.length - 1].key, "E", "rejected last");
  });

  test("unitAt: inside, on boundaries, before a sentence on the same line", () => {
    assert.strictEqual(unitAt(units, 0, lineOf), 0);
    assert.strictEqual(unitAt(units, 5, lineOf), 1);
    assert.strictEqual(unitAt(units, 7, lineOf), 1); // end of u1
    assert.strictEqual(unitAt(units, 11.5, lineOf), -1); // after the last unit of line 0, next starts on line 1
    assert.strictEqual(unitAt(units, 19, lineOf), 4);
    assert.strictEqual(unitAt(units, 25, lineOf), -1);
    // cursor in the indentation of line 1 (0-based) before unit 3, which starts on that line (1-based 2)
    assert.strictEqual(unitAt([unit(0, 0, 3, 1), unit(1, 12, 15, 2)], 11, lineOf), -1);
    assert.strictEqual(unitAt([unit(0, 0, 3, 1), unit(1, 13, 15, 2)], 12, lineOf), 1);
    const touching = [unit(0, 0, 4, 1), unit(1, 4, 8, 1)];
    assert.strictEqual(unitAt(touching, 4, () => 0), 1);
  });

  test("nextOpenUnit wraps in both directions", () => {
    const { seg, data } = fixture();
    const st = unitStates(seg, data);
    assert.strictEqual(nextOpenUnit(st, 0), 3);
    assert.strictEqual(nextOpenUnit(st, 3), 3); // only one: wraps to itself
    assert.strictEqual(nextOpenUnit(st, 4, -1), 3);
    assert.strictEqual(nextOpenUnit(st, -1), 3);
    assert.strictEqual(nextOpenUnit(st.map((s) => ({ ...s, open: 0 })), 0), -1);
  });

  test("shortSpan", () => {
    assert.strictEqual(shortSpan("  a\n b "), "a b");
    assert.strictEqual(shortSpan("x".repeat(50), 10), "xxxxxxxxx…");
  });
});
