import assert from "node:assert/strict";
import fs from "node:fs";

const query = fs.readFileSync(new URL("./catalog-query.ts", import.meta.url), "utf8");
const controls = fs.readFileSync(new URL("../components/catalog-controls.tsx", import.meta.url), "utf8");
const localeDir = new URL("../i18n/", import.meta.url);
const supportedLocales = [
  "en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl",
  "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he",
];
const localeFiles = supportedLocales.map((locale) => `${locale}.ts`);

assert.match(query, /attribute_key/);
assert.match(query, /attribute_value/);
assert.match(controls, /attributes\?/);
assert.match(controls, /<label htmlFor="catalog-attribute"/);
assert.match(controls, /<span>\{t\("market\.attribute"\)\}<\/span>/);
assert.match(controls, /<label htmlFor="catalog-attribute-value"/);
assert.match(controls, /<span>\{t\("market\.value"\)\}<\/span>/);
for (const localeFile of localeFiles) {
  const locale = fs.readFileSync(new URL(localeFile, localeDir), "utf8");
  assert.match(locale, /["']market\.attribute["']\s*:/, `${localeFile} must define market.attribute`);
  assert.match(locale, /["']market\.value["']\s*:/, `${localeFile} must define market.value`);
}
assert.match(controls, /\.values \|\| \[\]/);
assert.match(controls, /attribute_key.*attribute_value.*in_stock/);
assert.match(controls, /next\.delete\("page"\)/);
console.log("T09 catalog attribute filter contract: ok");
