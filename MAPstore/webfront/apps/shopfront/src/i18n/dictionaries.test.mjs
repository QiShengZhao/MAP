import test from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { LANGS } from "./locale.ts";
import en from "./en.ts";

const languages = LANGS.map(l => l.code);
assert.equal(new Set(languages).size, 22);
const variables = value => (value.match(/\{\w+\}/g) ?? []).sort();

test("literal t() keys in buyer components are covered by the base dictionary", () => {
  const src = fileURLToPath(new URL("../", import.meta.url));
  for (const file of readdirSync(src, { recursive: true }).filter(name => /\.tsx?$/.test(name))) {
    const source = readFileSync(join(src, file), "utf8");
    for (const [, key] of source.matchAll(/\bt\(\s*["']([\w.:-]+)["']/g)) {
      assert.ok(en[key]?.trim(), file + " references missing key " + key);
    }
  }
});

for (const lang of languages) {
  test(lang + " has every buyer string and preserves interpolation variables", async () => {
    const { default: dictionary } = await import("./" + lang + ".ts");
    assert.deepEqual(Object.keys(dictionary).sort(), Object.keys(en).sort(), lang + " unexpected dictionary keys");
    for (const key of ["market.merchants", "search.browseMerchants", "cart.mixedSeller", "merchant.allStores", "offers.title"]) {
      assert.equal(dictionary[key], undefined, lang + " retired seller entry " + key);
    }
    const missing = Object.keys(en).filter(key => !dictionary[key]?.trim());
    assert.equal(missing.length, 0, lang + " missing " + missing.length + " strings, including " + missing.slice(0, 5));
    for (const [key, value] of Object.entries(en)) {
      assert.deepEqual(variables(dictionary[key]), variables(value), lang + " placeholders in " + key);
    }
  });
}
