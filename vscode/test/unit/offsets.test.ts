import * as assert from "assert";
import { OffsetMap } from "../../src/offsets";

suite("OffsetMap", () => {
  test("identity for BMP text", () => {
    const m = new OffsetMap("Schrödinger \\cite{a} – ok");
    assert.ok(m.identity);
    assert.strictEqual(m.toUtf16(7), 7);
    assert.strictEqual(m.toCodePoint(7), 7);
  });

  test("round trip around surrogate pairs (python code points vs UTF-16)", () => {
    const text = "a😀b𝒜c d";
    const m = new OffsetMap(text);
    const cps = Array.from(text); // code points, like a python str
    for (let cp = 0; cp <= cps.length; cp++) {
      const u16 = m.toUtf16(cp);
      assert.strictEqual(text.slice(u16), cps.slice(cp).join(""), `cp ${cp}`);
      assert.strictEqual(m.toCodePoint(u16), cp);
    }
  });
});
