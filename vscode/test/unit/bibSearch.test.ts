/** Unit tests for the VS Code-free helpers of feature D (src/features/bibSearchCore.ts). */
import * as assert from "assert";
import {
  authorsShort, bibSummary, looksLikeBibtex, quietRule, resultRow, SerialQueue, validKey,
} from "../../src/features/bibSearchCore";

suite("bibSearchCore", () => {
  test("bibSummary uses the web UI wording", () => {
    assert.strictEqual(bibSummary(undefined), "");
    assert.strictEqual(bibSummary({ added: [], missing: [] }), "");
    const s = bibSummary({ added: [{ key: "A2020" }, { key: "B2021" }], missing: ["X1900"],
      same_as: { C2024: "DeC2024" }, removed_chars: { A2020: "☃" }, error: "boom" });
    assert.strictEqual(s, " · added to references.bib: A2020, B2021 · NO bib entry found for: X1900"
      + " · C2024 is DeC2024 in your bib — cite DeC2024 instead · removed characters in A2020 (☃) · bib update failed: boom");
  });

  test("quietRule: notify on additions and on new problems only", () => {
    const ok = quietRule({ added: [], missing: [] }, undefined);
    assert.deepStrictEqual([ok.notify, ok.bad], [false, false]);
    const add = quietRule({ added: [{ key: "A" }], missing: [] }, ok.note);
    assert.deepStrictEqual([add.notify, add.bad], [true, false]);
    const miss = quietRule({ added: [], missing: ["X"] }, ok.note);
    assert.deepStrictEqual([miss.notify, miss.bad], [true, true]);
    const again = quietRule({ added: [], missing: ["X"] }, miss.note);
    assert.deepStrictEqual([again.notify, again.bad], [false, true]);
    const other = quietRule({ added: [], missing: ["X", "Y"] }, again.note);
    assert.strictEqual(other.notify, true);
    const err = quietRule({ added: [], missing: [], error: "disk full" }, ok.note);
    assert.deepStrictEqual([err.notify, err.bad], [true, true]);
    const same = quietRule({ added: [], missing: [], same_as: { A: "B" } }, ok.note);
    assert.strictEqual(same.notify, true);
    // additions always notify, even with an old problem
    assert.strictEqual(quietRule({ added: [{ key: "Z" }], missing: ["X"] }, miss.note).notify, true);
  });

  test("authorsShort handles JSON lists and plain strings", () => {
    assert.strictEqual(authorsShort('["A", "B"]'), "A, B");
    assert.strictEqual(authorsShort('["A", "B", "C", "D"]'), "A et al.");
    assert.strictEqual(authorsShort("Smith, J. and Doe, K."), "Smith, J. and Doe, K.");
    assert.strictEqual(authorsShort(null), "");
    assert.strictEqual(authorsShort(["X", "Y", "Z"]), "X, Y, Z");
  });

  test("resultRow formats a search result", () => {
    const r = resultRow({ key: "Hollis2001", title: "Suspended crystal bridges", authors: '["Hollis", "Vey"]', year: 2001,
      in_bib: true, has_pdf: true, match: "author", passages: [{ text: "We demonstrate  a suspended\nbridge.", page: 3 }],
      p_support: 0.876 } as never);
    assert.strictEqual(r.label, "Hollis2001");
    assert.strictEqual(r.description, "Hollis, Vey · 2001 · in bib · author match · P(support) 0.88");
    assert.strictEqual(r.detail, "Suspended crystal bridges — “We demonstrate a suspended bridge.” (p. 3)");
    const t = resultRow({ key: "K", in_bib: false, has_pdf: false, match: "text" });
    assert.strictEqual(t.description, "not in bib");
    assert.strictEqual(t.detail, "");
  });

  test("validKey / looksLikeBibtex", () => {
    assert.strictEqual(validKey("Smith2020"), undefined);
    assert.strictEqual(validKey("De:Valmont_2024+b"), undefined);
    assert.ok(validKey(""));
    assert.ok(validKey("bad key"));
    assert.ok(validKey("x".repeat(81)));
    assert.ok(looksLikeBibtex("@article{x,\n title={y}}"));
    assert.ok(looksLikeBibtex("text before @Book (k, ...)"));
    assert.ok(!looksLikeBibtex("mail me @ home"));
    assert.ok(!looksLikeBibtex(undefined));
  });

  test("SerialQueue runs one job per key and coalesces bursts into one follow-up with the latest argument", async () => {
    const calls: string[] = [];
    let release!: () => void;
    const gate = new Promise<void>((r) => { release = r; });
    const q = new SerialQueue<string, string>(async (key, arg) => {
      calls.push(`${key}:${arg}`);
      if (arg === "1") await gate;
      return arg;
    });
    const p1 = q.submit("a", "1");
    const p2 = q.submit("a", "2");
    const p3 = q.submit("a", "3");
    const pb = q.submit("b", "x");            // other key runs at once
    await new Promise((r) => setTimeout(r, 10));
    assert.deepStrictEqual(calls, ["a:1", "b:x"]);
    release();
    assert.deepStrictEqual(await Promise.all([p1, p2, p3, pb]), ["3", "3", "3", "x"]);
    assert.deepStrictEqual(calls, ["a:1", "b:x", "a:3"]);
    await q.idle();
    // errors do not wedge the queue
    const bad = new SerialQueue<number, number>(async (_k, n) => { if (n === 0) throw new Error("x"); return n; });
    assert.strictEqual(await bad.submit("k", 0), undefined);
    assert.strictEqual(await bad.submit("k", 5), 5);
  });
});
