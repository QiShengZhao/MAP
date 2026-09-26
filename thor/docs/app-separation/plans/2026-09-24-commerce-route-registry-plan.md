# Commerce ERP Route Registry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Commerce's own ERP route smoke meaningful and passing by recording verified page API dependencies.

**Architecture:** Keep `ERP_NAVIGATION` as route metadata and the Commerce-only smoke script as gate. For each route, list one actual `erpApi` method reached by that route's page/component tree; the smoke script verifies each listed name exists on `erpApi` in addition to route and permission fields. This validates route metadata without pretending to validate live backend execution.

**Tech Stack:** TypeScript, esbuild, Node route smoke.

---

### Task 1: Strengthen smoke before filling metadata

**Files:** Modify `MAPstore/webfront/scripts/route-smoke.ts`, root `README.md`.

- [x] Import `erpApi` from `apps/erp/src/api`; create its method catalog using a typed inert `ApiClient` without sending requests.
- [x] Fail if any `apiMethods` entry is absent from that catalog, in addition to the existing route/permission/nonempty assertions.
- [x] Run `npm run route-smoke` under `MAPstore/webfront`; it failed on the first empty route row as expected.

### Task 2: Fill verified route mappings

**Files:** Modify `MAPstore/webfront/apps/erp/src/navigation.tsx`, root `README.md`.

- [x] Fill the 11 empty rows with confirmed page calls: `/`→`statsOverview`, `/exceptions`→`erpEvents`, `/stock`→`products`, `/sourcing`→`suppliers`, `/orders`→`shopOrders`, `/logistics`→`logisticsShipments`, `/customers`→`crmContacts`, `/marketing`→`marketingOverview`, `/store`→`erpShopProfile`, `/stats`→`statsOverview`, `/tools`→`merchantApiKeys`.
- [x] Commerce `npm run route-smoke` passed for 12 routes, `npm run build:erp` passed, and final `git diff --check` exited 0.
- [x] Record this as navigation metadata verification, not browser/server/API contract acceptance. Commerce identity/gateway separation remains open.

### Task 3: Repair the migrated Commerce-only legacy contract

**Files:** Modify `tests/test_frontend_route_smoke_boundary.py`, `MAPstore/webfront/apps/erp/src/lib/platform-commerce.contract.mjs`, root `README.md`.

- [x] Reproduce the legacy contract failure: ENOENT opening retired `webfront/apps/console/src/navigation.tsx`.
- [x] Add a boundary test asserting the Commerce contract does not read Thor Console source and executes successfully; observed red on the old cross-source path.
- [x] Remove the cross-app read, correct the explicit route count from 11 to 12, and run the Python boundary tests (2 passed) plus the Node contract (passed).
