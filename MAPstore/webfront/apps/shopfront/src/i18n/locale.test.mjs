import test from "node:test";
import assert from "node:assert/strict";
import { resolveLanguage, currentLang, rememberLanguage, interpolate } from "./locale.ts";
import { localizedMarkets, STOREFRONT_MARKETS } from "./markets.ts";
import { money, formatDate } from "../lib/format.ts";

test("language preference, browser variants and unsupported values", () => {
  for (const input of ["zh_Hant", "zh-Hant-TW", "zh-hk", "zh-MO", "zh-TW"]) {
    assert.equal(resolveLanguage(null, [input]), "zh-TW");
  }
  assert.equal(resolveLanguage("bad", ["xx", "zh-Hans-HK"]), "zh-CN");
  assert.equal(resolveLanguage("de", ["zh-TW"]), "de");
  assert.equal(resolveLanguage(null, ["pt-BR"]), "pt");
  assert.equal(resolveLanguage(null, ["en"], "de"), "de");
  assert.equal(resolveLanguage("fr", ["en"], "de"), "fr");
  assert.equal(resolveLanguage(null, ["en"], "invalid"), "en");
  assert.equal(resolveLanguage(null, ["xx"]), "en");
});

test("market names change without changing the destination taxonomy", () => {
  const labels = { "zh-CN": "美国", "zh-TW": "美國", en: "United States", de: "Vereinigte Staaten" };
  for (const [lang, label] of Object.entries(labels)) {
    const markets = localizedMarkets(lang);
    const identity = ({ name, ...rest }) => rest;
    assert.deepEqual(markets.map(identity), STOREFRONT_MARKETS.map(identity));
    assert.equal(markets.find(x => x.code === "US").name, label);
  }
  assert.equal(localizedMarkets("zh-CN").find(x => x.code === "TW").name, "中国台湾地区");
  assert.equal(localizedMarkets("zh-TW").find(x => x.code === "HK").name, "中國香港特別行政區");
});

test("language, money and dates stay synchronized when browser storage is blocked", () => {
  Object.defineProperty(globalThis, "localStorage", { configurable: true, get() { throw new Error("blocked"); } });
  try {
    rememberLanguage("de");
    assert.equal(currentLang(), "de");
    assert.equal(money(1299, "USD"), new Intl.NumberFormat("de", { style: "currency", currency: "USD" }).format(12.99));
    assert.equal(formatDate("2026-03-25T12:00:00"), "25. März 2026");
  } finally {
    delete globalThis.localStorage;
  }
});

test("repeated placeholders preserve literal buyer and seller input", () => {
  assert.equal(interpolate("{x} {x} {y}", { x: "$& {y}", y: 1 }), "$& {y} $& {y} 1");
});
