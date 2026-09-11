/**
 * route-smoke.ts 的执行入口。
 *
 * 仓库里没有 ts-node/tsx 依赖，route-smoke.ts 又需要走 TS 类型擦除 + 相对路径解析，
 * 所以这里用已有的 esbuild（vite 的间接依赖，webfront/node_modules 里已经有）把它
 * bundle 成一份纯 ESM，写到系统临时目录执行完就删，不在仓库里落任何构建产物。
 */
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

const outFile = join(tmpdir(), `map-route-smoke-${process.pid}-${Date.now()}.mjs`);
writeFileSync(outFile, result.outputFiles[0].contents);

try {
  await import(pathToFileURL(outFile).href);
} finally {
  unlinkSync(outFile);
}
