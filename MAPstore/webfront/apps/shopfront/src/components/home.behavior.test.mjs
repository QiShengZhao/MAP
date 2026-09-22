import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const componentPath = fileURLToPath(new URL("./home.tsx", import.meta.url));
const stylePath = fileURLToPath(new URL("../styles/marketplace.css", import.meta.url));

test("HomePage keeps the live discovery contract and complete UI states", async () => {
  const [source, styles] = await Promise.all([readFile(componentPath, "utf8"), readFile(stylePath, "utf8")]);
  assert.match(source, /useCategories\(\)/);
  assert.match(source, /useMarketplaceProducts\(\{ sort: "new", limit: 12 \}\)/);
  assert.match(source, /useNavigate\(\)/);
  assert.match(source, /new URLSearchParams\(\{ q: query \}\)/);
  assert.match(source, /navigate\(\{ pathname: "\/search", search:/);
  assert.match(source, /<section className="marketplace-intro marketplace-command" aria-labelledby="marketplace-title"/);
  assert.match(source, /<h1 id="marketplace-title"/);
  assert.match(source, /categories\.isLoading/);
  assert.match(source, /categories\.isError/);
  assert.match(source, /latest\.isLoading/);
  assert.match(source, /latest\.isError/);
  assert.match(source, /<EmptyState/);
  assert.match(source, /<label className="sr-only" htmlFor="home-search"/);
  assert.match(source, /<input id="home-search" name="q" type="search"/);
  assert.doesNotMatch(source, /action="\/search"/);
  assert.doesNotMatch(source, /mock|fixture|fake|sample/i);
  assert.match(styles, /prefers-reduced-motion/);
  assert.match(styles, /marketplace-search/);
  assert.match(styles, /@media \(max-width:639px\)/);
});
