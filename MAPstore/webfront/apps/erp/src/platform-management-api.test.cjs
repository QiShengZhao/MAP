const assert = require("node:assert/strict");
const { test } = require("node:test");
const { resolve } = require("node:path");
const { buildSync } = require("esbuild");

const bundle = buildSync({ entryPoints: [resolve(__dirname, "api.ts")], bundle: true, write: false, format: "cjs", platform: "node" });
const compiled = { exports: {} };
new Function("require", "module", "exports", bundle.outputFiles[0].text)(require, compiled, compiled.exports);
const { erpApi } = compiled.exports;

function transport() {
  const calls = [];
  const api = Object.fromEntries(["get", "post"].map(method => [method, async (...args) => {
    calls.push([method, ...args]);
    return { events: [] };
  }]));
  return { owner: erpApi(api), calls };
}

test("content and review audit requests identify the real resource, not the platform tenant feed", async () => {
  const { owner, calls } = transport();
  await owner.platformContentAudit("merchant-post");
  await owner.platformReviewAudit("merchant-review");
  assert.deepEqual(calls, [
    ["get", "/v1/platform/content-governance/merchant-post/audit"],
    ["get", "/v1/platform/reviews/merchant-review/audit"],
  ]);
});

test("the after-sales audit feed always carries an explicit real tenant", async () => {
  const { owner, calls } = transport();
  await owner.platformAfterSalesAudit("merchant-tenant");
  assert.deepEqual(calls, [["get", "/v1/platform/after-sales/audit", { tenant_id: "merchant-tenant" }]]);
  calls.length = 0;
  for (const tenant of [undefined, "", "   "]) {
    await assert.rejects(async () => owner.platformAfterSalesAudit(tenant), /租户/);
  }
  assert.deepEqual(calls, [], "invalid audit scope cannot fall back to the canonical platform tenant");
});

for (const action of ["approve", "reject"]) {
  test(`refund ${action} requires a reason of at most 1000 characters before making a money request`, async () => {
    const { owner, calls } = transport();
    const decide = action === "approve" ? owner.approvePlatformRefund : owner.rejectPlatformRefund;
    for (const body of [undefined, {}, { reason: "" }, { reason: "   " }, { reason: "理".repeat(1001) }]) {
      await assert.rejects(async () => decide("refund-one", body), /原因|1000/);
    }
    assert.deepEqual(calls, [], "invalid decisions issue no HTTP request");
    const reason = "理".repeat(1000);
    await decide("refund-one", { reason: `  ${reason}  ` });
    assert.deepEqual(calls, [["post", `/v1/platform/refund-requests/refund-one/${action}`, { reason }]]);
  });
}
