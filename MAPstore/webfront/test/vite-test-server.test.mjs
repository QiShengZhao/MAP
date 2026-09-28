import assert from "node:assert/strict";
import test from "node:test";
import { access } from "node:fs/promises";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "./vite-test-server.mjs";

test("SSR component servers disable plugin-added browser optimizers before private cache cleanup", async () => {
  let callerResolved = false;
  const server = await createTestViteServer({
    root: fileURLToPath(new URL("../apps/erp", import.meta.url)),
    configFile: false,
    plugins: [{
      name: "fixture-client-optimization",
      config: () => ({ optimizeDeps: { noDiscovery: false, include: ["react", "react-dom"] } }),
      configResolved: () => { callerResolved = true; },
    }],
  });
  const privateDirectory = dirname(server.config.cacheDir);
  try {
    assert.equal(callerResolved, true, "caller plugins must still run");
    for (const environment of Object.values(server.environments)) {
      assert.equal(environment.config.optimizeDeps.noDiscovery, true);
      assert.deepEqual(environment.config.optimizeDeps.include, []);
      assert.equal(environment.depsOptimizer, undefined, "SSR tests never serve optimized browser bundles");
    }
    await access(privateDirectory);
  } finally {
    await server.close();
  }
  await assert.rejects(access(privateDirectory), { code: "ENOENT" });
  await server.close(); // idempotent cleanup of this server only
});

test("async caller configResolved cannot restart optimizers before environments reach configureServer", async () => {
  let callerResolved = 0;
  let callerConfigured = 0;
  let callerLoaded = 0;
  const beforeConfigure = [];
  const server = await createTestViteServer({
    root: fileURLToPath(new URL("../apps/erp", import.meta.url)),
    configFile: false,
    plugins: [{
      name: "fixture-async-client-optimization",
      async configResolved(config) {
        // Reproduce Vite's parallel configResolved hooks, not a timing-based fix.
        await new Promise((resolve) => setTimeout(resolve, 1));
        const optimizers = [config.optimizeDeps, config.ssr.optimizeDeps,
          ...Object.values(config.environments).map(environment => environment.optimizeDeps)];
        for (const optimizer of optimizers) {
          optimizer.noDiscovery = false;
          optimizer.include = ["react", "react-dom"];
        }
        callerResolved += 1;
      },
      configureServer(server) {
        callerConfigured += 1;
        for (const environment of Object.values(server.environments)) {
          beforeConfigure.push({
            name: environment.name,
            noDiscovery: environment.config.optimizeDeps.noDiscovery,
            include: [...environment.config.optimizeDeps.include],
            optimizer: environment.depsOptimizer,
          });
        }
      },
      resolveId(id) { if (id === "virtual:fixture-caller") return "\0fixture-caller"; },
      load(id) {
        if (id === "\0fixture-caller") {
          callerLoaded += 1;
          return "export const callerValue = 42;";
        }
      },
    }],
  });
  const privateDirectory = dirname(server.config.cacheDir);
  try {
    assert.equal(callerResolved, 1, "caller config hooks must complete exactly once");
    assert.equal(callerConfigured, 1, "caller server hooks must still run");
    assert.deepEqual(beforeConfigure.map(environment => environment.name).sort(), ["client", "ssr"]);
    for (const environment of beforeConfigure) {
      assert.equal(environment.noDiscovery, true, `${environment.name} must be disabled before configureServer`);
      assert.deepEqual(environment.include, []);
      assert.equal(environment.optimizer, undefined, "no optimizer may be constructed before the server hook");
    }
    for (const environment of Object.values(server.environments)) {
      assert.equal(environment.config.optimizeDeps.noDiscovery, true);
      assert.deepEqual(environment.config.optimizeDeps.include, []);
      assert.equal(environment.depsOptimizer, undefined);
    }
    const loaded = await server.ssrLoadModule("virtual:fixture-caller");
    assert.equal(loaded.callerValue, 42, "real SSR loading must retain caller resolve/load hooks");
    assert.equal(callerLoaded, 1);
    await access(privateDirectory);
  } finally {
    await server.close();
  }
  await assert.rejects(access(privateDirectory), { code: "ENOENT" });
  await server.close();
});
