/* Run after `vite build`: node src/lib/production-assets.contract.mjs */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const appRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const dist = path.resolve(appRoot, "../../../static/store");
if (!fs.existsSync(dist)) throw new Error("production store build is missing; run npm run build first");

const forbidden = [
  "Neo Porcelain",
  "青花瓷跨境商城",
  "porcelain-inspired",
  "Qinghua New Chapter",
  "porcelain.css",
  "commondatastorage.googleapis.com/gtv-videos-bucket/sample",
  "ForBiggerBlazes.mp4",
  "ForBiggerJoyrides.mp4",
  "ForBiggerEscapes.mp4",
  "青花玲珑碗",
  "/mock/bowl-1.svg",
];
const files = [];
function walk(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full);
    else files.push(full);
  }
}
walk(dist);
for (const file of files) {
  const content = fs.readFileSync(file);
  const text = content.toString("utf8");
  for (const marker of forbidden) {
    if (text.includes(marker)) throw new Error(`production asset contains forbidden placeholder/mock marker ${marker}: ${file}`);
  }
}
if (files.some((file) => file.includes(`${path.sep}mock${path.sep}`))) throw new Error("production build must not publish the mock asset directory");

console.log(`shopfront production assets contract: ok (${files.length} files scanned)`);
