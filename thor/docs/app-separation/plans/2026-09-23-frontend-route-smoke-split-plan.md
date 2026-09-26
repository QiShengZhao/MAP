# Frontend Route Smoke Split Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Thor and Commerce frontend route smoke tests independently runnable without importing one application's source from the other.

**Architecture:** Thor's smoke imports only `CONSOLE_NAVIGATION`; Commerce gets its own local smoke importing `ERP_NAVIGATION`. Both use their own frontend workspace's esbuild to bundle the TypeScript entry and run the output from a temporary file.

**Tech Stack:** TypeScript, Node.js, esbuild, pytest source-boundary test.

---

### Task 1: Separate source ownership

**Files:** Modify `thor/webfront/scripts/route-smoke.ts`; create `MAPstore/webfront/scripts/route-smoke.ts`; create `MAPstore/webfront/scripts/run-route-smoke.mjs`; modify `MAPstore/webfront/package.json`; create `tests/test_frontend_route_smoke_boundary.py`; modify `README.md`.

- [ ] Write a failing Python test asserting Thor's smoke does not contain an import from `MAPstore` and Commerce's own smoke imports `../apps/erp/src/navigation`. Run `.venv/bin/python -m pytest -q tests/test_frontend_route_smoke_boundary.py` and observe Thor's current import fail.
- [ ] Replace Thor's TypeScript entry with the exact one-owner check below and add the Commerce mirror:

```typescript
// Thor entry
import { CONSOLE_NAVIGATION } from "../apps/console/src/navigation";
for (const row of CONSOLE_NAVIGATION) {
  if (!row.route || !row.permission || !row.apiMethods.length) throw new Error("console route registry incomplete");
}
console.log(`route smoke ok: console=${CONSOLE_NAVIGATION.length}`);

// Commerce entry (in a separate file)
import { ERP_NAVIGATION } from "../apps/erp/src/navigation";
for (const row of ERP_NAVIGATION) {
  if (!row.route || !row.permission || !row.apiMethods.length) throw new Error("erp route registry incomplete");
}
console.log(`route smoke ok: erp=${ERP_NAVIGATION.length}`);
```

- [ ] Commerce `run-route-smoke.mjs` uses its local `esbuild.buildSync({entryPoints:[entry],bundle:true,platform:"node",format:"esm",write:false})`, writes one temporary `.mjs` under `tmpdir()`, dynamically imports it, and deletes it in `finally`. Add `"route-smoke": "node scripts/run-route-smoke.mjs"` to Commerce package scripts.
- [ ] Re-run the Python test and `npm run route-smoke` separately in `thor/webfront` and `MAPstore/webfront`; both must pass without the other application's source tree in their bundle. Update root README and relevant frontend READMEs with the actual independent checks.
