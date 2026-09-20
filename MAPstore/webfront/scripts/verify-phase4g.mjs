import { existsSync, readFileSync, readdirSync } from "node:fs";
import { resolve, relative } from "node:path";

const appRoot = resolve(new URL("..", import.meta.url).pathname);
const repoRoot = resolve(appRoot, "../..");
const shopRoot = resolve(appRoot, "apps/shopfront");
const erpRoot = resolve(appRoot, "apps/erp");
const sharedRoot = resolve(repoRoot, "MAPstore/webfront/packages/shared");
const report = [];
const failures = [];
function check(label, condition, detail) {
  if (condition) report.push(`PASS  ${label}${detail ? ` — ${detail}` : ""}`);
  else failures.push(`${label}${detail ? ` — ${detail}` : ""}`);
}
function read(path) { return readFileSync(path, "utf8"); }

// 1) 22-language key and placeholder contract. Missing non-English keys are intentional
// English fallback; mismatched placeholders are not allowed because they break interpolation.
const i18nDir = resolve(shopRoot, "src/i18n");
const languageCodes = ["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"];
const langFiles = Object.fromEntries(languageCodes.map((code) => [code, resolve(i18nDir, `${code === "zh-CN" ? "zh-CN" : code}.ts`)]));
const keyPattern = /^\s*["']([^"']+)["']\s*:/gm;
const valuePattern = /^\s*["']([^"']+)["']\s*:\s*(["'`])((?:\\.|(?!\2).)*)\2\s*,?\s*$/gm;
function dictionary(path) {
  const source = read(path);
  const keys = new Set([...source.matchAll(keyPattern)].map((m) => m[1]));
  const values = new Map([...source.matchAll(valuePattern)].map((m) => [m[1], m[3]]));
  return { keys, values };
}
const dictionaries = Object.fromEntries(Object.entries(langFiles).map(([code, path]) => [code, dictionary(path)]));
check("i18n language files", Object.values(langFiles).every(existsSync), "22 configured languages have dictionaries");
const enKeys = dictionaries.en.keys;
const fallbackSummary = [];
for (const code of languageCodes) {
  const dict = dictionaries[code];
  const missing = [...enKeys].filter((key) => !dict.keys.has(key));
  fallbackSummary.push(`${code}:${missing.length}`);
  const mismatches = [];
  for (const key of enKeys) {
    const base = dictionaries.en.values.get(key);
    const translated = dict.values.get(key);
    if (!base || !translated) continue;
    const placeholders = (value) => [...value.matchAll(/\{([A-Za-z0-9_]+)\}/g)].map((m) => m[1]).sort().join(",");
    if (placeholders(base) !== placeholders(translated)) mismatches.push(key);
  }
  check(`${code} placeholders`, mismatches.length === 0, mismatches.length ? mismatches.slice(0, 4).join(", ") : "consistent with en");
}
check("i18n fallback policy", dictionaries.en.keys.size > 0, `${enKeys.size} base keys; intentional fallback counts ${fallbackSummary.join(" ")}`);
const i18nIndex = read(resolve(i18nDir, "index.tsx"));
check("RTL language contract", i18nIndex.includes('const RTL = new Set(["ar", "he"') && i18nIndex.includes("document.documentElement.dir"), "Arabic/Hebrew set document dir=rtl");
check("22-language registry", i18nIndex.includes('code: "ar"') && i18nIndex.includes('code: "he"') && (i18nIndex.match(/code:/g) ?? []).length === 22, "LANGS registry has exactly 22 entries");

// 2) Shared foundations contract: this is a static quality gate, not a visual/a11y claim.
const tokenPath = resolve(sharedRoot, "tokens.css");
const tokens = existsSync(tokenPath) ? read(tokenPath) : "";
check("shared token file", Boolean(tokens), relative(repoRoot, tokenPath));
for (const token of ["prefers-reduced-motion", "focus-visible", "--map-color-focus", "padding-inline", "border-inline-end-color"]) check(`token ${token}`, tokens.includes(token));

// 3) Key route SEO wiring. Runtime head rendering still needs manual/browser verification.
const appSource = read(resolve(shopRoot, "src/App.tsx"));
const seoSource = read(resolve(shopRoot, "src/seo/useSeo.ts"));
for (const route of ['path="/"', 'path="/shop"', 'path="/product/:slug"', 'path="/c/:slug"', 'path="/search"', 'path="/compare"']) check(`SEO route ${route}`, appSource.includes(route) || appSource.includes(route.replace('path="', "path='")), "route registered");
for (const contract of ["document.title", 'name: "description"', 'name: "robots"', 'setLink("canonical"', 'property: "og:title"', "setJsonLd"]) check(`SEO contract ${contract}`, seoSource.includes(contract));
const staticHtml = read(resolve(shopRoot, "index.html"));
check("static SEO baseline", /<html\s+lang=/.test(staticHtml) && staticHtml.includes('name="description"') && staticHtml.includes('property="og:title"'), "index.html has crawl/share baseline");

// 3b) Shopfront runtime-quality contract. These checks prove that the shipped
// source has the required affordances; real browser/device rendering remains
// explicitly listed below and is never inferred from strings alone.
const shopPagesSource = read(resolve(shopRoot, "src/pages/shop.tsx"));
const shopStylesSource = read(resolve(shopRoot, "src/styles/marketplace.css"));
const compareSource = read(resolve(shopRoot, "src/state/compare.ts"));
check("shopfront 200% baseline", staticHtml.includes('name="viewport"') && staticHtml.includes("width=device-width") && !staticHtml.includes("user-scalable=no"), "viewport permits browser zoom");
check("shopfront keyboard focus", shopStylesSource.includes(":focus-visible") && shopPagesSource.includes("aria-label") && shopPagesSource.includes('type=\"button\"'), "controls expose focus/labels");
check("shopfront reduced-motion", shopStylesSource.includes("@media (prefers-reduced-motion: reduce)"), "motion rules are present");
check("shopfront responsive layout", shopStylesSource.includes("@media (max-width:") && shopPagesSource.includes("overflow-x-auto") && shopPagesSource.includes("sm:grid-cols"), "breakpoint and overflow affordances are present");
check("shopfront search error semantics", shopPagesSource.includes("SearchErrorState") && shopPagesSource.includes('data-status="error"') && shopPagesSource.includes('role="alert"') && shopPagesSource.includes("refetch"), "error is assertive and retryable");
check("shopfront compare persistence", compareSource.includes('STORAGE_KEY = "mapshop_compare_v1"') && compareSource.includes("COMPARE_SCHEMA_VERSION = 1") && compareSource.includes("MAX_COMPARE_ITEMS = 3"), "versioned storage with three-item cap");
check("shopfront RTL wiring", i18nIndex.includes('const RTL = new Set(["ar", "he"') && i18nIndex.includes("document.documentElement.dir"), "Arabic/Hebrew direction is runtime-wired");

// 4) Mock policy: only api/client.ts may import mock fixtures, and the gate must be DEV+explicit flag.
const sourceFiles = [];
function walk(dir) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = resolve(dir, entry.name);
    if (entry.isDirectory()) walk(path);
    else if (/\.(ts|tsx)$/.test(entry.name)) sourceFiles.push(path);
  }
}
walk(resolve(shopRoot, "src"));
const mockImports = sourceFiles.flatMap((path) => read(path).split("\n").map((line, index) => ({ path, line, index: index + 1 })).filter((item) => /from ["'][^"']*mock["']/.test(item.line)));
check("mock import ownership", mockImports.every((item) => item.path.endsWith("/api/client.ts")), mockImports.length ? mockImports.map((item) => relative(repoRoot, item.path)).join(", ") : "no direct mock imports");
const clientSource = read(resolve(shopRoot, "src/api/client.ts"));
check("mock fail-closed gate", clientSource.includes("import.meta.env.DEV") && clientSource.includes('VITE_USE_MOCK === "1"'), "DEV and explicit VITE_USE_MOCK=1 required");

// 5) Build artifact budgets. Report raw bytes; gzip/network and Web Vitals require real deployment.
const artifactBudgets = [
  { label: "shopfront JS", dir: resolve(repoRoot, "MAPstore/static/store/assets"), re: /\.js$/, max: 450 * 1024 },
  { label: "shopfront CSS", dir: resolve(repoRoot, "MAPstore/static/store/assets"), re: /\.css$/, max: 80 * 1024 },
  { label: "ERP JS", dir: resolve(repoRoot, "MAPstore/static/erp/assets"), re: /\.js$/, max: 550 * 1024 },
  { label: "ERP CSS", dir: resolve(repoRoot, "MAPstore/static/erp/assets"), re: /\.css$/, max: 60 * 1024 },
];
for (const budget of artifactBudgets) {
  const files = existsSync(budget.dir) ? readdirSync(budget.dir).filter((name) => budget.re.test(name)) : [];
  const rows = files.map((name) => ({ name, bytes: readFileSync(resolve(budget.dir, name)).byteLength })).sort((a, b) => b.bytes - a.bytes);
  const largest = rows[0];
  check(`${budget.label} budget`, Boolean(largest) && largest.bytes <= budget.max, largest ? `${largest.name} ${largest.bytes}B / ${budget.max}B` : "no build artifact");
  report.push(`INFO  ${budget.label} artifacts: ${rows.map((row) => `${row.name}=${row.bytes}B`).join(" ") || "none"}`);
}

console.log("4G automated quality gate");
for (const line of report) console.log(line);
console.log("\n4G manual/real-environment checks (not claimed by this script):");
console.log("PENDING a11y: keyboard/screen-reader/contrast audit in both apps");
console.log("PENDING visual: RTL/LTR visual regression at responsive breakpoints");
console.log("PENDING browser: 200% zoom, keyboard traversal, compare persistence across a real reload, and reduced-motion rendering");
console.log("PENDING Web Vitals: deployed storefront/ERP RUM or Lighthouse evidence");
console.log("PENDING PDA/weak network: real device and throttled network workflow");
if (failures.length) {
  console.error("\n4G automated failures:");
  failures.forEach((failure) => console.error(`FAIL  ${failure}`));
  process.exitCode = 1;
} else {
  console.log("\n4G automated gate: PASS (manual/real-environment checks remain pending)");
}
