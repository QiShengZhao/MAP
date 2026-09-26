import { buildSync } from "esbuild";
import { writeFileSync, unlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const entry = join(here, "route-smoke.ts");
const result = buildSync({
  entryPoints: [entry],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const outFile = join(tmpdir(), `shop-route-smoke-${process.pid}-${Date.now()}.mjs`);
writeFileSync(outFile, result.outputFiles[0].contents);
try {
  await import(pathToFileURL(outFile).href);
} finally {
  unlinkSync(outFile);
}
