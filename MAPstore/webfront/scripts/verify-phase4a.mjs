import { readFileSync, existsSync } from "node:fs";
import { resolve } from "node:path";

const appRoot = resolve(new URL("..", import.meta.url).pathname);
const sharedRoot = resolve(appRoot, "packages/shared");
const files = {
  shared: resolve(sharedRoot, "src/ui.tsx"),
  index: resolve(sharedRoot, "src/index.ts"),
  tokens: resolve(sharedRoot, "tokens.css"),
  preset: resolve(sharedRoot, "tailwind-preset.cjs"),
  shopUi: resolve(appRoot, "apps/shopfront/src/components/ui.tsx"),
  erpUi: resolve(appRoot, "apps/erp/src/components/ui.tsx"),
};
for (const [name, path] of Object.entries(files)) {
  if (!existsSync(path)) throw new Error(`4A contract missing: ${name} (${path})`);
}
const shared = readFileSync(files.shared, "utf8");
const index = readFileSync(files.index, "utf8");
const tokens = readFileSync(files.tokens, "utf8");
const shopUi = readFileSync(files.shopUi, "utf8");
const erpUi = readFileSync(files.erpUi, "utf8");
for (const status of ["empty", "loading", "error", "forbidden", "partial", "stale", "offline"]) {
  if (!shared.includes(`"${status}"`)) throw new Error(`4A status missing: ${status}`);
}
for (const token of ["--map-color-brand", "--map-color-focus", "prefers-reduced-motion", "border-inline-end-color"]) {
  if (!tokens.includes(token)) throw new Error(`4A accessibility/token contract missing: ${token}`);
}
for (const source of [shopUi, erpUi]) if (!source.includes("@shop/shared")) throw new Error("Both apps must consume @shop/shared");
if (!index.includes('export * from "./ui"')) throw new Error("Shared UI must be exported from package entry");
if (!shared.includes("FoundationStatus") || !shared.includes("featureFlag") || !shared.includes("useFeatureFlag(FOUNDATION_FLAG)")) throw new Error("Feature/state contract missing");
if (!shopUi.includes("hint ?? \"\"")) throw new Error("Shopfront empty state must not leak shared-language fallback copy");
console.log("4A foundation contract: PASS (7 states, tokens, accessibility, dual-app consumption)");
