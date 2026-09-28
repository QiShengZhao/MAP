import { appendFileSync, chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const appDir = resolve(new URL(".", import.meta.url).pathname, "..");
const root = resolve(appDir, "../../../../..");
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
const gatewayPort = process.env.SHOPFRONT_T06_GATEWAY_PORT || "8826";
const shopfrontPort = process.env.SHOPFRONT_T06_SHOPFRONT_PORT || "5826";
const artifactDir = process.env.SHOPFRONT_T06_ARTIFACT_DIR || `/tmp/map-t06-product-offer-${Date.now()}`;
mkdirSync(artifactDir, { recursive: true });

function start(command, args, env, cwd, logPath) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  let stdout = ""; let stderr = "";
  child.stdout.on("data", chunk => { const text = chunk.toString(); stdout += text; appendFileSync(logPath, text); });
  child.stderr.on("data", chunk => { const text = chunk.toString(); stderr += text; appendFileSync(logPath, text); });
  return { child, get logs() { return `${stdout}\n${stderr}`; } };
}

function waitForReady(processInfo) {
  return new Promise((resolveReady, reject) => {
    const rl = createInterface({ input: processInfo.child.stdout });
    const timer = setTimeout(() => reject(new Error("T06 harness READY timeout")), 30_000);
    rl.on("line", line => {
      if (line.startsWith("READY ")) { clearTimeout(timer); resolveReady(line); }
    });
    processInfo.child.once("error", reject);
    processInfo.child.once("exit", code => { if (code !== null && code !== 0) reject(new Error(`T06 harness exited ${code}`)); });
  });
}

async function waitForHttp(url) {
  for (let i = 0; i < 120; i += 1) {
    try { const response = await fetch(url); if (response.status < 500) return; } catch {}
    await new Promise(resolveWait => setTimeout(resolveWait, 100));
  }
  throw new Error(`T06 Shopfront did not become ready: ${url}`);
}

const processLog = `${artifactDir}/process.log`;
writeFileSync(processLog, "");
const harness = start(python, [resolve(root, "integration/commerce/t06-product-offer-harness.py")], { PYTHONPATH: `${root}/backend:${root}` }, root, processLog);
let vite;
try {
  const readyLine = await waitForReady(harness);
  const gateway = readyLine.match(/gateway=(\S+)/)?.[1];
  if (!gateway) throw new Error(`Malformed T06 READY line: ${readyLine}`);
  vite = start(resolve(appDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", shopfrontPort], { VITE_API_TARGET: gateway }, appDir, processLog);
  const shopfront = `http://127.0.0.1:${shopfrontPort}`;
  await waitForHttp(`${shopfront}/store/`);
  const command = `cd ${appDir}\nMAP_PYTHON=${python} node acceptance/t06-product-offer-real-browser.runner.mjs`;
  writeFileSync(`${artifactDir}/hubble-command.sh`, `${command}\n`);
  chmodSync(`${artifactDir}/hubble-command.sh`, 0o755);

  const browser = start(process.execPath, [resolve(appDir, "acceptance/product-offer-real-browser.playwright.mjs")], {
    SHOPFRONT_T06_BASE: shopfront,
    SHOPFRONT_T06_PRODUCT_A: "t06-product-a",
    SHOPFRONT_T06_SHOP_A: "t06-merchant-alpha",
    SHOPFRONT_T06_PRODUCT_B: "t06-product-b",
    SHOPFRONT_T06_SHOP_B: "t06-merchant-beta",
    SHOPFRONT_T06_NO_SELLER_PRODUCT: "t06-no-seller",
    SHOPFRONT_T06_ARTIFACT_DIR: artifactDir,
  }, appDir, processLog);
  const result = await new Promise(resolveResult => browser.child.once("exit", (code, signal) => resolveResult({ code, signal })));
  writeFileSync(`${artifactDir}/runner.log`, `${harness.logs}\n${vite.logs}\n${browser.logs}`);
  if (result.code !== 0) throw new Error(`T06 Playwright failed (code=${result.code}, signal=${result.signal}); evidence=${artifactDir}`);
  console.log(JSON.stringify({ passed: true, gateway, shopfront, evidence: artifactDir, hubble_command: `${artifactDir}/hubble-command.sh` }, null, 2));
} catch (error) {
  writeFileSync(`${artifactDir}/runner.log`, `${harness.logs}\n${vite?.logs || ""}\n${String(error?.stack || error)}`);
  console.error(`${error?.stack || error}\nT06 evidence: ${artifactDir}/runner.log`);
  process.exitCode = 1;
} finally {
  vite?.child.kill("SIGTERM");
  harness.child.kill("SIGTERM");
}
