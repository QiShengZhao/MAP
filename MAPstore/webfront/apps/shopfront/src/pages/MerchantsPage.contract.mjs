import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { fileURLToPath } from "node:url";

const source = readFileSync(fileURLToPath(new URL("./MerchantsPage.tsx", import.meta.url)), "utf8");

test("merchant directory exposes real API failure and manual retry", () => {
  assert.match(source, /queryFn:\s*\(\)\s*=>\s*shopApi\.getShops\(/);
  assert.match(source, /retry:\s*false/);
  assert.match(source, /directory\.isError[\s\S]*role="alert"[\s\S]*directory\.refetch\(\)/);
});

test("merchant directory makes loading and empty states explicit", () => {
  assert.match(source, /directory\.isLoading[\s\S]*aria-busy="true"/);
  assert.match(source, /!directory\.data\?\.shops\.length[\s\S]*t\("common\.empty"\)/);
  assert.match(source, /q\s*\?\s*<button[\s\S]*navigate\(1, ""\)[\s\S]*t\("common\.viewAll"\)/);
});

test("merchant search and cards remain keyboard reachable", () => {
  assert.match(source, /<form[\s\S]*onSubmit=/);
  assert.match(source, /<input[\s\S]*aria-label=\{t\("market\.merchants"\)\}/);
  assert.match(source, /<button[^>]*type="submit"/);
  assert.match(source, /<Link[\s\S]*to=\{`\/shop\/\$\{encodeURIComponent\(shop\.store_slug\)\}`\}/);
});
