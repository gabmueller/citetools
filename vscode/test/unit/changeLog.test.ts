import * as assert from "assert";
import { ChangeLog, mapThroughChange, mapThroughChanges } from "../../src/changeLog";

const ins = (at: number, text: string) => ({ rangeOffset: at, rangeLength: 0, text });
const rep = (at: number, len: number, text: string) => ({ rangeOffset: at, rangeLength: len, text });

suite("changeLog (positions remembered across edits)", () => {
  test("edits before / after / at the offset", () => {
    assert.strictEqual(mapThroughChange(10, ins(0, "abc")), 13);
    assert.strictEqual(mapThroughChange(10, ins(20, "abc")), 10);
    assert.strictEqual(mapThroughChange(10, ins(10, "abc")), 13, "typing at the place moves it along");
    assert.strictEqual(mapThroughChange(10, rep(2, 3, "")), 7);
    assert.strictEqual(mapThroughChange(10, rep(5, 5, "xy")), 7, "replacement ending at it: behind the new text");
    assert.strictEqual(mapThroughChange(10, rep(10, 4, "xy")), 10, "replacement starting at it: stays in front");
    assert.strictEqual(mapThroughChange(10, rep(8, 4, "")), undefined, "inside a replaced range: gone");
  });

  test("several changes of one event (descending, as VS Code reports multi-cursor edits)", () => {
    assert.strictEqual(mapThroughChanges(10, [ins(30, "x"), ins(5, "yy"), ins(0, "z")]), 13);
  });

  test("ChangeLog maps through the versions after the remembered one", () => {
    const l = new ChangeLog();
    l.record("u", 2, [ins(0, "% comment\n")]); // 10 chars
    l.record("u", 3, [rep(100, 5, "")]);
    l.record("u", 4, [ins(50, "abc")]);
    assert.strictEqual(l.map("u", 20, 1, 4), 30);
    assert.strictEqual(l.map("u", 120, 1, 4), 128, "after all three edits: +10, -5, +3");
    assert.strictEqual(l.map("u", 20, 2, 4), 20);
    assert.strictEqual(l.map("u", 20, 4, 4), 20);
    assert.strictEqual(l.map("u", 20, 1, 5), undefined, "change to version 5 not seen");
    assert.strictEqual(l.map("u", 20, 5, 4), undefined);
    assert.strictEqual(l.map("other", 20, 1, 2), undefined);
  });

  test("ChangeLog refuses versions dropped by the size limit, and forgets closed documents", () => {
    const l = new ChangeLog(2);
    for (let v = 2; v <= 5; v++) l.record("u", v, [ins(0, "x")]);
    assert.strictEqual(l.map("u", 10, 3, 5), 12);
    assert.strictEqual(l.map("u", 10, 2, 5), undefined, "version 3 was trimmed");
    l.forget("u");
    assert.strictEqual(l.map("u", 10, 4, 5), undefined);
  });
});
