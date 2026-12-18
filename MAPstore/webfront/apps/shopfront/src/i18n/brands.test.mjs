import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { JSDOM } from "jsdom";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";
import { LANGS, interpolate } from "./locale.ts";
import en from "./en.ts";

test("platform store mastheads use localized copy and keep their brand names", async t => {
  const vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
  t.after(() => vite.close());
  const { SelfOperatedBrandMasthead, SELF_OPERATED_BRANDS } = await vite.ssrLoadModule("/src/storefront/self-operated-brands.tsx");
  const { I18nCtx } = await vite.ssrLoadModule("/src/i18n/context.ts");
  assert.equal(SELF_OPERATED_BRANDS.length, 21);
  for (const { code: lang } of LANGS) {
    const { default: dict } = await import("./" + lang + ".ts");
    const translate = (key, vars) => interpolate(dict[key], vars);
    const html = renderToStaticMarkup(h(MemoryRouter, null,
      h(I18nCtx.Provider, { value: { lang, t: translate } },
        SELF_OPERATED_BRANDS.map(brand => h(SelfOperatedBrandMasthead, { key: brand.id, brand, count: 1234 })))));
    const sections = JSDOM.fragment(html).querySelectorAll("[data-self-brand]");
    assert.equal(sections.length, SELF_OPERATED_BRANDS.length);
    sections.forEach((section, index) => {
      const brand = SELF_OPERATED_BRANDS[index];
      const prefix = "brand." + brand.id.slice(-2) + ".";
      assert.equal(section.querySelector("h1").textContent, brand.name);
      for (const [selector, field] of [["p", "eyebrow"], ["h2", "title"], [".self-store-masthead-copy > span", "description"]]) {
        const key = prefix + field;
        assert.equal(section.querySelector(selector).textContent, dict[key], lang + " " + key);
        if (lang !== "en") assert.notEqual(dict[key], en[key], lang + " " + key);
      }
      assert.equal(section.querySelector("em").textContent, translate("shop.productCount", { n: (1234).toLocaleString(lang) }));
    });
  }
});
