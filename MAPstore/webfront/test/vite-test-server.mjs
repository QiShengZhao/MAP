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

// Component tests load source through Vite's SSR middleware. They do not need
// a browser HMR socket; enabling one makes Vite try to claim a shared test
// websocket port. Every server also gets a private dependency cache so one
// test cannot trigger re-optimization in another test process.
export async function createTestViteServer(options = {}) {
  const appRoot = options.root || process.cwd();
  const requireFromApp = createRequire(join(appRoot, "package.json"));
  const { createServer } = await import(requireFromApp.resolve("vite"));
  const ownedDir = options.cacheDir ? null : await mkdtemp(join(tmpdir(), "map-vite-component-"));
  const cacheDir = options.cacheDir || join(ownedDir, "deps");
  let server;
  try {
    server = await createServer({
      ...options,
      cacheDir,
      server: {
        ...options.server,
        middlewareMode: options.server?.middlewareMode ?? true,
        hmr: false,
        ws: false,
        watch: null,
      },
    });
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
