/* Run after `vite build`: node src/lib/production-mock-gate.contract.mjs */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const appRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const dist = process.argv[2] ? path.resolve(process.argv[2]) : path.resolve(appRoot, "../../../static/store");
assert(fs.existsSync(dist), "Shopfront production build is missing; run npm run build first");

const clientSource = fs.readFileSync(path.join(appRoot, "src/api/client.ts"), "utf8");
assert(clientSource.includes('import.meta.env.DEV && import.meta.env.VITE_USE_MOCK === "1"'),
  "mock fallback must require DEV and the explicit VITE_USE_MOCK=1 flag");
const layoutSource = fs.readFileSync(path.join(appRoot, "src/components/layout.tsx"), "utf8");
assert(layoutSource.includes("export function MockBadge") && layoutSource.includes("if (!on) return null"),
  "mock badge must remain hidden until a development fixture is actually active");

const files = [];
function walk(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full);
    else files.push(full);
  }
}
walk(dist);
assert(!files.some((file) => path.basename(file).toLowerCase().includes("mock")),
  "production output must not contain a mock-named chunk or asset");

const forbidden = [
  "api/mock",
  "Development fixture. Not a real offer.",
  "[DEMO]",
  "demo-1",
];
for (const file of files) {
  const text = fs.readFileSync(file, "utf8");
  const marker = forbidden.find((candidate) => text.includes(candidate));
  assert(!marker, `production output contains mock marker ${marker}: ${file}`);
}

console.log(`shopfront production mock gate: PASS (${files.length} files; real API only; no mock badge/chunk/flag/fixture markers)`);
