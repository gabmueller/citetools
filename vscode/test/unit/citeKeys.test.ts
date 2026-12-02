import * as assert from "assert";
import { diagnosticMessage, fixesFor, KeyInfo, maskComments, parseCites } from "../../src/features/citeKeys";

suite("citeKeys.parseCites", () => {
  test("keys with exact offsets, like citeditor/bib.py cited_keys", () => {
    const t = "a~\\cite{A, B} \\textcite[p.~3]{C} % \\cite{D}\n\\parencite*[see][]{E} 50\\% \\cites{F} \\nocite{*}";
    const occ = parseCites(t);
    assert.deepStrictEqual(occ.map((o) => o.key), ["A", "B", "C", "E", "F"]);
    for (const o of occ) assert.strictEqual(t.slice(o.start, o.end), o.key);
    assert.ok(t.slice(occ[0].cmdStart, occ[0].cmdEnd) === "\\cite{A, B}");
  });

  test("multi-line argument and escaped percent", () => {
    const t = "x \\cite{Alpha2020,\n  Beta2021} 5\\% more \\cite{Gamma2022}% c \\cite{No}\n";
    const occ = parseCites(t);
    assert.deepStrictEqual(occ.map((o) => o.key), ["Alpha2020", "Beta2021", "Gamma2022"]);
    for (const o of occ) assert.strictEqual(t.slice(o.start, o.end), o.key);
  });

  test("maskComments keeps the length", () => {
    const t = "a % b\n\\% c % d";
    const m = maskComments(t);
    assert.strictEqual(m.length, t.length);
    assert.strictEqual(m, "a    \n\\% c    ");
  });
});

suite("citeKeys.fixesFor", () => {
  const base: KeyInfo = { key: "Hansdotir2022", valid: true, in_bib: false };

  test("typo: Did you mean <bib key> first and preferred; close pool keys only without a close bib key", () => {
    const close = [{ key: "Hansdottir2022", in_bib: true, dist: 1 }, { key: "Hansdotir2021", in_bib: false, dist: 1 }];
    const f = fixesFor({ ...base, close });
    assert.deepStrictEqual(f.map((x) => [x.kind, x.key, !!x.preferred]), [["replace", "Hansdottir2022", true]]);
    assert.strictEqual(f[0].title, "Did you mean Hansdottir2022?");
    const g = fixesFor({ ...base, close: close.slice(1) });
    assert.deepStrictEqual(g.map((x) => [x.key, !!x.preferred]), [["Hansdotir2021", true]]);
    assert.match(g[0].title, /^Resolve to Hansdotir2021 \(pool paper/);
  });

  test("same paper in the bib under another key; addable; resolve", () => {
    assert.deepStrictEqual(fixesFor({ ...base, key: "Valmont2024", same_as: "DeValmont2024" }).map((x) => x.key),
      ["DeValmont2024"]);
    const f = fixesFor({ ...base, key: "dAubrac2024", addable: true, resolve: "DeValmont2024" });
    assert.deepStrictEqual(f.map((x) => [x.kind, x.title]),
      [["add", "Add bib entry for dAubrac2024"], ["replace", "Resolve to DeValmont2024 (pool paper, not in the bib yet)"]]);
    assert.ok(f[0].preferred);
  });

  test("unknown key: no fixes, message says so", () => {
    assert.deepStrictEqual(fixesFor({ ...base, key: "Zzyzxq1900", close: [] }), []);
    assert.match(diagnosticMessage({ ...base, key: "Zzyzxq1900" }), /not in any thesis bib file and is unknown/);
    assert.match(diagnosticMessage({ ...base, close: [{ key: "Hansdottir2022", in_bib: true, dist: 1 }] }), /did you mean Hansdottir2022\?/);
  });
});
