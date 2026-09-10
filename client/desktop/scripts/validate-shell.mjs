import { readFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");

const readJson = async (relativePath) =>
  JSON.parse(await readFile(resolve(root, relativePath), "utf8"));
const readText = async (relativePath) =>
  readFile(resolve(root, relativePath), "utf8");

const config = await readJson("src-tauri/tauri.conf.json");
const capability = await readJson("src-tauri/capabilities/default.json");
const packageJson = await readJson("package.json");
const cargoToml = await readText("src-tauri/Cargo.toml");
const libRs = await readText("src-tauri/src/lib.rs");

const failures = [];
const check = (condition, message) => {
  if (!condition) failures.push(message);
};

check(
  config.build?.frontendDist === "https://www.metaflowing.com/desktop/",
  "production frontendDist must be the canonical HTTPS desktop URL",
);
check(
  config.build?.devUrl === "http://localhost:8000/desktop/",
  "devUrl must remain the pinned localhost desktop route",
);
check(
  typeof config.app?.security?.csp === "string" &&
    !config.app.security.csp.includes("'unsafe-eval'") &&
    config.app.security.csp.includes("default-src 'self'") &&
    config.app.security.csp.includes("object-src 'none'") &&
    config.app.security.csp.includes("connect-src 'self'") &&
    config.app.security.csp.includes("navigate-to 'self'"),
  "security.csp must be explicit and restrictive",
);
check(
  JSON.stringify(config.app?.security?.capabilities) ===
    JSON.stringify(["remote-desktop"]),
  "tauri config must explicitly select the remote-desktop capability",
);
check(
  !Object.hasOwn(config.app ?? {}, "windows"),
  "the main window must be built in Rust so navigation hooks cannot drift",
);
check(
  capability.identifier === "remote-desktop" &&
    capability.local === false &&
    capability.remote?.urls?.length === 1 &&
    capability.remote.urls[0] === "https://www.metaflowing.com/desktop/*" &&
    Array.isArray(capability.permissions) &&
    capability.permissions.length === 0,
  "remote-desktop capability must have an exact remote URL scope and no IPC permissions",
);
check(
  !config.app?.security?.csp?.includes("null") &&
    !JSON.stringify(capability).includes("core:default"),
  "the shell must not use null CSP or core:default permissions",
);
check(
  libRs.includes("on_navigation(is_allowed_navigation)") &&
    libRs.includes("NewWindowResponse::Deny"),
  "Rust shell must install navigation and fail-closed new-window handlers",
);
check(
  libRs.includes('const PRODUCTION_URL: &str = "https://www.metaflowing.com/desktop/"') &&
    libRs.includes('const START_URL: &str = "http://localhost:8000/desktop/"') &&
    libRs.includes('concat!("MAP-Desktop/", env!("CARGO_PKG_VERSION"))'),
  "Rust shell must pin production/dev origins and derive user-agent version from Cargo",
);

const versions = [
  ["package.json", packageJson.version],
  ["tauri.conf.json", config.version],
  ["Cargo.toml", cargoToml.match(/^version\s*=\s*"([^"]+)"/m)?.[1]],
];
const version = versions[0][1];
for (const [name, value] of versions) {
  check(value && value === version, `${name} version must match ${version ?? "package version"}`);
}
check(
  /tauri\s*=\s*\{\s*version\s*=\s*"2\.11\.1"/.test(cargoToml),
  "Tauri must retain a minimum patched version of 2.11.1",
);

if (failures.length) {
  console.error("Desktop shell validation failed:");
  for (const failure of failures) console.error(`- ${failure}`);
  process.exitCode = 1;
} else {
  console.log(`Desktop shell validation passed (version ${version}).`);
}
