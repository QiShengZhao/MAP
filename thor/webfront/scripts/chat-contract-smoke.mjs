import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import { transformSync } from "esbuild";

const scriptsDir = dirname(fileURLToPath(import.meta.url));
const helperPath = resolve(scriptsDir, "../apps/client/src/chat/applicationSelection.ts");
const source = readFileSync(helperPath, "utf8");
const { code } = transformSync(source, { loader: "ts", format: "cjs" });
const module = { exports: {} };
vm.runInNewContext(code, { module, exports: module.exports });
const { chooseApplicationId } = module.exports;

const apps = [
  { application_id: "app-a", name: "Alpha" },
  { application_id: "app-b", name: "Beta" },
];
assert.equal(chooseApplicationId("app-b", apps), "app-b");
assert.equal(chooseApplicationId("retired-app", apps), "app-a");
assert.equal(chooseApplicationId(null, apps), "app-a");
assert.equal(chooseApplicationId("app-a", []), null);

const delegationPath = resolve(scriptsDir, "../apps/client/src/chat/delegationState.ts");
assert.ok(existsSync(delegationPath), "delegation state reducer must exist");
const delegationModule = { exports: {} };
const delegationCode = transformSync(readFileSync(delegationPath, "utf8"), {
  loader: "ts", format: "cjs",
}).code;
vm.runInNewContext(delegationCode, {
  module: delegationModule, exports: delegationModule.exports,
});
const { reduceDelegationNotice, delegationStatus, isRunActive } = delegationModule.exports;
const base = { child_run_id: "child-1", wait_id: "wait-1", target: "researcher" };
const created = { seq: 10, type: "agent.delegation.created", data: base };
const waiting = { seq: 11, type: "agent.delegation.waiting", data: base };
const result = { seq: 13, type: "agent.delegation.result", data: { ...base, status: "completed" } };
let notices = reduceDelegationNotice([], created, "created");
notices = reduceDelegationNotice(notices, waiting, "waiting");
assert.equal(notices.length, 1);
assert.equal(notices[0].text, "waiting");
notices = reduceDelegationNotice(notices, result, "result");
notices = reduceDelegationNotice(notices, waiting, "stale replay");
assert.equal(notices.length, 1);
assert.equal(notices[0].text, "result");
assert.equal(notices[0].seq, 13);
assert.equal(delegationStatus("agent.delegation.waiting"), "waiting_children");
assert.equal(delegationStatus("agent.delegation.resumed"), "running");
assert.equal(delegationStatus("agent.delegation.result"), null);
assert.equal(isRunActive("waiting_children"), true);
assert.equal(isRunActive("completed"), false);

const ssePath = resolve(scriptsDir, "../packages/shared/src/realtime/sse.ts");
const sseModule = { exports: {} };
const sseCode = transformSync(readFileSync(ssePath, "utf8"), {
  loader: "ts", format: "cjs",
}).code;
vm.runInNewContext(sseCode, { module: sseModule, exports: sseModule.exports });
assert.ok(Array.isArray(sseModule.exports.RUN_EVENT_TYPES), "SSE event catalog must be testable");
for (const type of [
  "agent.delegation.created", "agent.delegation.waiting",
  "agent.delegation.resumed", "agent.delegation.result",
]) {
  assert.ok(sseModule.exports.RUN_EVENT_TYPES.includes(type), `${type} must be subscribed`);
}

for (const [app, target] of [["client", "desktop"], ["console", "admin"]]) {
  const config = readFileSync(resolve(scriptsDir, `../apps/${app}/vite.config.ts`), "utf8");
  assert.match(config, new RegExp(`outDir: "\\.\\./\\.\\./\\.\\./platform/static/${target}"`));
  assert.doesNotMatch(config, /backend\/app\/static/);
}
const fingerprint = readFileSync(resolve(scriptsDir, "../../scripts/fingerprint_static.sh"), "utf8");
assert.match(fingerprint, /thor\.platform\.platform_services\.static_fingerprint/);
assert.doesNotMatch(fingerprint, /MAPstore/);
console.log("chat selection, delegation and Thor static checks passed");
