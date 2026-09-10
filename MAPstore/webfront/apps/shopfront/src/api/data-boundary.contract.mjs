import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { fileURLToPath, pathToFileURL } from "node:url";
import { dirname, join, resolve } from "node:path";
import { build } from "vite";

const appRoot = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const testCacheDir = mkdtempSync(join(tmpdir(), "map-shopfront-data-boundary-"));

try {
  const bundleDir = join(testCacheDir, "bundle");
  const bundlePath = join(bundleDir, "client.mjs");
  await build({
    root: appRoot,
    configFile: false,
    cacheDir: join(testCacheDir, "vite-cache"),
    define: {
      "import.meta.env.DEV": "true",
      "import.meta.env.VITE_USE_MOCK": '"1"',
    },
    resolve: { alias: { "@": resolve(appRoot, "src") } },
    build: {
      ssr: resolve(appRoot, "src/api/client.ts"),
      outDir: bundleDir,
      emptyOutDir: true,
      rollupOptions: { output: { entryFileNames: "client.mjs" } },
    },
  });
  const { shopApi, mockState, ShopApiError } = await import(pathToFileURL(bundlePath).href);
  const response = (status, body) => new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
  const resetDemo = () => mockState.set(false);

  globalThis.fetch = async () => { throw new TypeError("network unreachable"); };
  const demoProducts = await shopApi.getProducts();
  assert.equal(mockState.active, true, "explicit development demo uses fixtures only for transport failure");
  assert.equal(demoProducts.items[0]?.id, "demo-1", "network failure returns clearly labelled demo fixture");

  resetDemo();
  globalThis.fetch = async () => response(403, { detail: "forbidden" });
  await assert.rejects(() => shopApi.getProducts(), (error) =>
    error instanceof ShopApiError && error.status === 403 && error.message === "forbidden");
  assert.equal(mockState.active, false, "authorization failure never activates demo data");

  globalThis.fetch = async () => response(404, { detail: "product missing" });
  await assert.rejects(() => shopApi.getProduct("missing"), (error) =>
    error instanceof ShopApiError && error.status === 404);
  assert.equal(mockState.active, false, "missing product never becomes a demo product");

  globalThis.fetch = async () => response(200, { products: [] });
  const empty = await shopApi.getProducts();
  assert.deepEqual(empty, { items: [], total: 0, fallback: false, suggestions: [], did_you_mean: null, facets: undefined, currencies: undefined },
    "a real empty catalog remains an empty result");
  assert.equal(mockState.active, false, "empty result never activates demo data");

  let marketplaceRequest = "";
  globalThis.fetch = async (url) => {
    marketplaceRequest = String(url);
    return response(200, { products: [], total: 0 });
  };
  await shopApi.getMarketplaceProducts({ min_price_cents: 1999, max_price_cents: 4999, sort: "price_asc" });
  const marketplaceQuery = new URL(marketplaceRequest, "http://local.test").searchParams;
  assert.equal(marketplaceQuery.get("min_price_cents"), "1999", "minimum price is sent as an inclusive minor-unit filter");
  assert.equal(marketplaceQuery.get("max_price_cents"), "4999", "maximum price is sent as an inclusive minor-unit filter");
  assert.equal(marketplaceQuery.get("min_price"), null, "client does not invent an incompatible major-unit filter");
  assert.equal(marketplaceQuery.get("max_price"), null, "client does not invent an incompatible major-unit filter");
  assert.equal(marketplaceQuery.get("sort"), "price_asc", "price filters travel with the real catalogue query");

  globalThis.fetch = async () => { throw new TypeError("network unreachable"); };
  await assert.rejects(() => shopApi.getCartProduct("demo-1"), TypeError,
    "cart inventory verification remains real-data-only in demo mode");

  globalThis.fetch = async () => response(503, { detail: "checkout unavailable" });
  await assert.rejects(() => shopApi.createOrder({ items: [] }, "boundary-test-key"), (error) =>
    error instanceof ShopApiError && error.status === 503,
  );
  assert.equal(mockState.active, false, "order failures never report a fake success");

  globalThis.fetch = async () => response(200, { theme: { primary: "#123456", radius: "10px" }, site: null });
  assert.deepEqual(await shopApi.getStorefrontTheme(), { theme: { primary: "#123456", radius: "10px" } },
    "a default theme with no site remains a successful, typed response");

  globalThis.fetch = async () => response(200, { theme: null });
  assert.deepEqual(await shopApi.getStorefrontTheme(), { theme: null },
    "a configured endpoint can explicitly select the base theme without becoming an error");

  globalThis.fetch = async () => response(200, {});
  await assert.rejects(() => shopApi.getStorefrontTheme(), ShopApiError,
    "a successful theme response must explicitly declare its base-theme state");

  globalThis.fetch = async () => response(404, { detail: "site not found" });
  await assert.rejects(() => shopApi.getStorefrontTheme(), (error) =>
    error instanceof ShopApiError && error.status === 404,
  );

  globalThis.fetch = async () => response(503, { detail: "theme unavailable" });
  await assert.rejects(() => shopApi.getStorefrontTheme(), (error) =>
    error instanceof ShopApiError && error.status === 503,
  );

  const appSource = readFileSync(resolve(appRoot, "src/App.tsx"), "utf8");
  assert(appSource.includes("useStorefrontTheme"), "theme application is driven by the observable query hook");
  assert(appSource.includes('t("common.loadError")') && appSource.includes('t("common.retry")') && appSource.includes('t("common.close")') && appSource.includes("refetch()") && !appSource.includes('className="fixed'),
    "theme failure is visible, dismissible, retryable, and never overlays shopping controls");

  console.log("PASS: demo fixtures are transport-only; HTTP, empty, cart inventory, order, and theme states stay real");
} finally {
  rmSync(testCacheDir, { recursive: true, force: true });
}
