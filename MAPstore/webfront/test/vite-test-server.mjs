import { mkdtemp, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";

const SHUTDOWN_TIMEOUT_MS = 2_000;
const CLEANUP_POLL_MS = 25;

const wait = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

async function waitForServerClosed(server) {
  const deadline = Date.now() + SHUTDOWN_TIMEOUT_MS;
  while (server.httpServer?.listening || server.ws?.httpServer?.listening) {
    if (Date.now() >= deadline) {
      throw new Error("Timed out waiting for the Vite test server to close");
    }
    await wait(CLEANUP_POLL_MS);
  }
}

async function removeOwnedDirectory(directory) {
  const deadline = Date.now() + SHUTDOWN_TIMEOUT_MS;
  let lastError;
  while (Date.now() < deadline) {
    try {
      await rm(directory, { recursive: true, force: true });
      return;
    } catch (error) {
      if (!['ENOTEMPTY', 'EBUSY', 'EPERM'].includes(error?.code)) throw error;
      lastError = error;
      await wait(CLEANUP_POLL_MS);
    }
  }
  throw new Error(`Timed out cleaning Vite test directory: ${directory}`, { cause: lastError });
}

function disableDependencyOptimizers(config) {
  const optimizers = [config.optimizeDeps, config.ssr?.optimizeDeps,
    ...Object.values(config.environments || {}).map(environment => environment.optimizeDeps)];
  for (const optimizer of optimizers) {
    if (!optimizer) continue;
    optimizer.noDiscovery = true;
    optimizer.include = [];
  }
}

// Component tests load source through Vite's SSR middleware. They do not need
// a browser HMR socket; enabling one makes Vite try to claim a shared test
// websocket port. Every server also gets a private dependency cache so one
// test cannot trigger re-optimization in another test process. Browser-only
// dependency prebundling can outlive close() in Vite 8; SSR tests load the real
// source modules and never serve those bundles. Disable it after every async
// configResolved hook completes, before Vite can construct an optimizer.
export async function createTestViteServer(options = {}) {
  const appRoot = options.root || process.cwd();
  const requireFromApp = createRequire(join(appRoot, "package.json"));
  const loadedVite = await import(requireFromApp.resolve("vite"));
  const { createServer, resolveConfig, version } = loadedVite.default ?? loadedVite;
  const ownedDir = options.cacheDir ? null : await mkdtemp(join(tmpdir(), "map-vite-component-"));
  const cacheDir = options.cacheDir || join(ownedDir, "deps");
  let server;
  try {
    const inlineConfig = {
      ...options,
      cacheDir,
      plugins: [...(options.plugins || []), {
        name: "component-test-no-browser-prebundling",
        enforce: "post",
        configureServer(server) {
          // Vite 5 awaits configResolved and configureServer before initDepsOptimizer.
          disableDependencyOptimizers(server.config);
        },
      }],
      server: {
        ...options.server,
        middlewareMode: options.server?.middlewareMode ?? true,
        hmr: false,
        ws: false,
        watch: null,
      },
    };
    if (Number(version.split(".")[0]) >= 8) {
      // Vite 8 constructs environments (and their optimizers) before
      // configureServer. resolveConfig awaits ALL parallel configResolved
      // hooks; createServer accepts this resolved config without rerunning them.
      const config = await resolveConfig(inlineConfig, "serve");
      disableDependencyOptimizers(config);
      server = await createServer(config);
    } else {
      server = await createServer(inlineConfig);
    }
  } catch (error) {
    if (ownedDir) await removeOwnedDirectory(ownedDir);
    throw error;
  }
  const close = server.close.bind(server);
  let closePromise;
  server.close = async (...args) => {
    if (closePromise) return closePromise;
    closePromise = (async () => {
      try {
        return await close(...args);
      } finally {
        await waitForServerClosed(server);
        if (ownedDir) await removeOwnedDirectory(ownedDir);
      }
    })();
    return closePromise;
  };
  return server;
}
