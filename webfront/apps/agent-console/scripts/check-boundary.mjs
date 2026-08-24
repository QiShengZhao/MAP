import { readdir, readFile } from "node:fs/promises";
const root = new URL("../", import.meta.url);
const files = [];
async function walk(url) {
  for (const entry of await readdir(url, { withFileTypes: true })) {
    const child = new URL(entry.name + (entry.isDirectory() ? "/" : ""), url);
    if (entry.isDirectory() && entry.name !== "dist" && entry.name !== "node_modules") await walk(child);
    else if (entry.isFile() && /\.(tsx?|html|css|json)$/.test(entry.name)) files.push(child);
  }
}
await walk(root);
const source = (await Promise.all(files.map((file) => readFile(file, "utf8")))).join("\n");
const forbidden = [
  /DATABASE_URL/i,
  /(?:backend|alembic)[\\/](?:app|versions|env)/i,
  /(?:postgres|mysql|sqlite):\/\//i,
  /\b(?:sk|pk)-[A-Za-z0-9]{12,}/i,
];
for (const pattern of forbidden) if (pattern.test(source)) throw new Error(`Agent Console boundary violation: ${pattern}`);
for (const required of ["/v1/agent-control", "/v1/agent-control/access-policies", "tenant_id", "idempotency_key", "approval_ref", "secret_ref", "501", "Applications", "Data Sources", "Connectors", "Bindings", "Policies", "Health", "Audit"]) {
  if (!source.includes(required)) throw new Error(`Agent Console contract missing: ${required}`);
}
if (source.includes("/v1/agent-control/policies")) throw new Error("legacy /policies endpoint must not be used");
console.log(`Agent Console boundary checks passed (${files.length} files)`);
