import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const ts = require("typescript");
const source = await readFile(new URL("../src/redaction.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const mod = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

const payload = {
  safe: "visible",
  secret_ref: "vault://tenant/connector",
  nested: { "ACCESS-TOKEN": "do-not-show", Authorization: "Bearer hidden", "api key": "hidden" },
  values: [{ cookie: "hidden", endpoint: "https://user:pass@example.com/v1" }],
};
const safe = mod.redactForDisplay(payload);
const serialized = JSON.stringify(safe);
if (!serialized.includes("reference present")) throw new Error("secret_ref was not represented safely");
if (serialized.includes("do-not-show") || serialized.includes("Bearer hidden") || serialized.includes("https://user:pass@example.com")) throw new Error("nested sensitive data leaked");
if (!serialized.includes("[redacted]")) throw new Error("sensitive fields were not redacted");
const error = mod.redactErrorBody({ detail: "https://admin:secret@example.com", token: "error-token" });
if (error.includes("admin:secret") || error.includes("error-token")) throw new Error("error body leaked sensitive data");
const malformedError = mod.redactErrorBody("token=error-token Authorization: Bearer hidden");
if (malformedError.includes("error-token") || malformedError.includes("Bearer hidden")) throw new Error("text error body leaked sensitive data");
console.log("Agent Console redaction tests passed");
