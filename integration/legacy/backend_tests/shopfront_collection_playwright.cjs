/* Real local buyer acceptance for published storefront collection bindings. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");

const SHOP = "http://127.0.0.1:5201/store";
const root = "/tmp/map-shopfront-collection-acceptance";
const evidence = { checks: [], responses: [], collectionResponses: [], runtimeErrors: [] };
fs.mkdirSync(root, { recursive: true });

function record(name, passed) {
  evidence.checks.push({ name, passed });
  assert.ok(passed, name);
}

async function section(page, title) {
  const heading = page.getByRole("heading", { name: title, exact: true });
  await heading.waitFor();
  return heading.locator("xpath=ancestor::section[1]");
}

async function run() {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    page.setDefaultTimeout(12000);
    const collectionReads = [];
    page.on("pageerror", error => evidence.runtimeErrors.push(error.message));
    page.on("response", response => {
      if (response.url().includes("/v1/shop/")) evidence.responses.push({ status: response.status(), url: response.url() });
      const url = new URL(response.url());
      if (url.pathname.endsWith("/v1/shop/products") && url.searchParams.get("category")) {
        collectionReads.push(response.json().then(body => evidence.collectionResponses.push({
          status: response.status(), url: response.url(), body,
        })));
      }
    });

    await page.goto(`${SHOP}/shop/collection-shop-a`, { waitUntil: "networkidle" });
    const bound = await section(page, "Bound collection");
    await Promise.all(collectionReads);
    const boundText = await bound.innerText();
    const boundResponse = evidence.collectionResponses.find(response => response.status === 200
      && Array.isArray(response.body?.products) && response.body.products.length > 0);
    const boundNames = boundResponse?.body?.products?.map(product => product.name) ?? [];
    record("published collection response is category-filtered to the current merchant and honors limit=1", !!boundResponse && boundNames.length === 1 && boundNames.every(name => name === "Bound Product One" || name === "Bound Product Two") && !boundNames.includes("A Other Product") && !boundNames.includes("Foreign Product"));
    record("bound collection DOM renders exactly the real filtered response without cross-category leakage", boundNames.length === 1 && boundText.includes(boundNames[0]) && ["Bound Product One", "Bound Product Two", "A Other Product", "Foreign Product"].filter(name => name !== boundNames[0]).every(name => !boundText.includes(name)));
    const empty = await section(page, "Empty collection");
    record("empty owned category renders its explicit empty state", (await empty.innerText()).includes("No products are currently available in this collection."));
    const retired = await section(page, "Retired collection");
    const retiredText = await retired.innerText();
    record("retired category does not leak all-store products", retiredText.includes("This collection category is not available in this store.") && !retiredText.includes("Bound Product One") && !retiredText.includes("A Other Product"));
    record("buyer response uses the exact A public storefront release", evidence.responses.some(response => response.status === 200 && response.url.includes("/v1/shop/storefront/pages/collection-shop-a") && new URL(response.url).searchParams.get("shop") === "collection-shop-a"));
    record("bound collection calls real category and category-filtered product APIs", evidence.responses.some(response => response.url.includes("/v1/shop/categories") && new URL(response.url).searchParams.get("shop") === "collection-shop-a") && evidence.responses.some(response => response.url.includes("/v1/shop/products") && new URL(response.url).searchParams.get("shop") === "collection-shop-a" && new URL(response.url).searchParams.get("category")));
    await page.screenshot({ path: `${root}/collection-a.png`, fullPage: true });

    await page.goto(`${SHOP}/shop/collection-shop-b`, { waitUntil: "networkidle" });
    const foreign = await section(page, "Foreign collection");
    const foreignText = await foreign.innerText();
    record("second merchant sees only its own published collection", foreignText.includes("Foreign Product") && !foreignText.includes("Bound Product One") && !foreignText.includes("A Other Product"));

    await page.route("**/v1/shop/products**", route => route.abort("connectionfailed"));
    await page.goto(`${SHOP}/shop/collection-shop-a`, { waitUntil: "domcontentloaded" });
    const errorBound = await section(page, "Bound collection");
    const errorText = await errorBound.innerText();
    record("genuine product API failure shows an explicit collection error without cached product cards", errorText.includes("Products in this collection are unavailable right now.") && !errorText.includes("Bound Product One") && !errorText.includes("Bound Product Two"));
    await page.screenshot({ path: `${root}/collection-error.png`, fullPage: true });
    await page.unroute("**/v1/shop/products**");
    record("no Shopfront runtime exceptions", evidence.runtimeErrors.length === 0);
  } finally {
    await browser.close();
  }
}

Promise.race([
  run(),
  new Promise((_, reject) => setTimeout(() => reject(new Error("collection acceptance exceeded 60 seconds")), 60_000)),
]).then(() => {
  console.log(JSON.stringify(evidence, null, 2));
}).catch(error => {
  evidence.fatal = String(error.stack || error);
  console.error(evidence.fatal);
  process.exitCode = 1;
}).finally(() => {
  fs.writeFileSync(`${root}/evidence.json`, JSON.stringify(evidence, null, 2));
});
