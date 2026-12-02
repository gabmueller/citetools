/** Shared mocha runner for the suites: runs every *.test.js in the suite's directory (TDD ui). */
import * as fs from "fs";
import * as path from "path";
import Mocha from "mocha";

export function runMocha(dir: string, timeout = 120000): Promise<void> {
  const mocha = new Mocha({ ui: "tdd", color: false, timeout, reporter: "spec" });
  if (process.env.MOCHA_GREP) mocha.grep(process.env.MOCHA_GREP);
  for (const f of fs.readdirSync(dir).filter((f) => f.endsWith(".test.js")).sort()) mocha.addFile(path.join(dir, f));
  return new Promise((resolve, reject) => {
    const runner = mocha.run((failures) => {
      // runTest.ts only counts a suite as passed when this file says so (an exit code alone can lie)
      if (process.env.CITEDITOR_TEST_RESULTFILE)
        fs.writeFileSync(process.env.CITEDITOR_TEST_RESULTFILE,
          JSON.stringify({ passes: runner.stats?.passes ?? 0, failures, pending: runner.stats?.pending ?? 0 }));
      if (failures) reject(new Error(`${failures} test(s) failed`));
      else resolve();
    });
  });
}
