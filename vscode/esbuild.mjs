// Bundles src/extension.ts -> dist/extension.js (what VS Code loads). Tests are compiled separately by tsc -> out/.
import * as esbuild from "esbuild";
import { copyFileSync, mkdirSync } from "node:fs";

// pdf.js for the built-in PDF viewer (media/pdfjs is generated, gitignored, shipped in the .vsix)
mkdirSync("media/pdfjs", { recursive: true });
for (const f of ["build/pdf.min.mjs", "build/pdf.worker.min.mjs", "web/pdf_viewer.css"]) copyFileSync(`node_modules/pdfjs-dist/${f}`, `media/pdfjs/${f.split("/").pop()}`);

const watch = process.argv.includes("--watch");
const opts = {
  entryPoints: ["src/extension.ts"],
  bundle: true,
  outfile: "dist/extension.js",
  external: ["vscode"],
  format: "cjs",
  platform: "node",
  target: "node20",
  sourcemap: true,
  logLevel: "warning",
};
if (watch) {
  const ctx = await esbuild.context(opts);
  await ctx.watch();
} else {
  await esbuild.build(opts);
}
