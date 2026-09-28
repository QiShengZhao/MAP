# Commerce Owned Database Router Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `executing-plans` to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Give Commerce an owned async database router that accepts only Commerce domain DSNs, and migrate each Commerce service's request sessions and readiness probes onto it one at a time.

**Architecture:** `MAPstore.core.database` owns logical Commerce database selection, lazy SQLAlchemy sessions, and PostgreSQL tenant/service RLS context. It reads only the four domain URL variables and never falls back to Thor's `DATABASE_URL`. Catalog, Order, Support, and ERP are consumers; authenticated service-context markers are set only after internal-token validation.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async sessions, pytest, Docker Compose/Kubernetes manifests.

---

### Task 1: Specify strict Commerce database routing

**Files:**
- Create: `MAPstore/tests/test_commerce_database_runtime.py`
- Create: `MAPstore/core/database.py`
- Modify: `MAPstore/core/db_bindings.py`

- [x] Test that `url_of(SUPPORT)` reads `SUPPORT_DATABASE_URL` and rejects a missing value even when `DATABASE_URL` is set.
- [x] Test that `url_of("platform")` and other non-Commerce names are rejected.
- [x] Test that `get_db_for(SUPPORT)` chooses tenant or service RLS context only from verified request state, never from an arbitrary request header.
- [x] Test that readiness queries the owned DB and its engine can be disposed.
- [x] Implement the router, session context helpers, Commerce logical DB name set, and connection-pool disposal.
- [x] Run `.venv/bin/python -m pytest -q -o asyncio_mode=auto MAPstore/tests/test_commerce_database_runtime.py --disable-warnings` (10 passed).

### Task 2: Move Support request sessions onto the Commerce router

**Files:**
- Modify: `MAPstore/services/shop_support/api.py`
- Modify: `MAPstore/services/shop_support/desk_api.py`
- Modify: `MAPstore/services/shop_support/internal_api.py`
- Modify: `MAPstore/services/shop_support/main.py`
- Modify: `backend/tests/conftest.py`
- Modify: `backend/tests/test_support_sla.py`
- Modify: `backend/tests/test_platform_order_support_rpc.py`
- Modify: `thor_platform` boundary tests under `MAPstore/tests/`

- [x] Verify with a failing test that successful Support internal-token validation marks the request as Commerce service context, while a rejected token does not.
- [x] Replace Support imports of `thor_platform.db` with `MAPstore.core.database`.
- [x] Make the internal SLA maintenance route set its DB service context only after the internal token passes.
- [x] Replace Thor's generic readiness call with a Support-owned database `SELECT 1` check, preserving the Redis ping and public 503 response.
- [x] Dispose the Support-owned Commerce database connection pool when its application lifespan shuts down.
- [x] Run the Support lifecycle test, SLA maintenance RPC, platform desk scope, and Order/Support RPC tests (18 + 5 passed).

### Task 3: Package and document the runtime ownership

**Files:**
- Modify: `MAPstore/services/Dockerfile.microservice`
- Modify: `MAPstore/core/db_bindings.py`
- Modify: `MAPstore/README.md`
- Modify: `README.md`
- Modify: `thor/docs/app-separation/progress.md`
- Modify: `thor/docs/app-separation/task_plan.md`

- [x] Extend the Commerce runtime image's explicit allow-list with `MAPstore/core/database.py`.
- [x] Run the Support image-copy contract and Commerce database tests.
- [x] Run `.venv/bin/python scripts/check_application_imports.py --root .` and strict mode; record 700 violations without weakening strict mode.
- [x] Run the artifact/deployment strict audit; record 76 violations. `git diff --check` passes, and root README describes remaining shared Redis, identity, ORM, and runtime dependencies.

### Task 4: Move Order request sessions onto the Commerce router

- [x] Add AST boundary and internal-auth context tests before replacing imports.
- [x] Replace Order runtime database-router imports, including payment-channel reads and worker sessions, with `MAPstore.core.database`.
- [x] Move Order readiness to its owned Order DB plus the existing Redis and SMTP checks; release its DB pool on shutdown.
- [x] Run Order/Support focused regressions and correct stale migration-path and structured-error-contract assertions found in the suite.

### Task 5: Move Catalog request sessions onto the Commerce router

- [x] Add failing AST boundary, internal-token context, and platform-mapping-role tests.
- [x] Replace Catalog runtime database-router imports and keep the fixed mapping-writer role in Commerce-owned code.
- [x] Move Catalog readiness to its owned Catalog DB plus the existing Redis check; release its DB pool on shutdown.
- [x] Run Catalog API/RLS/SEO/content regressions. The first broad run produced 68 passed, 3 skipped, 10 deselected, and 2 failures from stale migration paths. After correcting those paths, the focused migration-path/auth rerun produced 3 passed and 1 skipped; the complete broad Catalog command was not rerun, so this is not recorded as a fully green suite.
- [x] Run the strict import audit without weakening it; update the global baseline and document the remaining cross-runtime dependency.

### Task 6: Move ERP request and worker sessions onto the Commerce router

- [x] Add failing AST, internal-auth, and platform-usage RPC tests.
- [x] Replace ERP request/background database-router imports with the Commerce-owned router and use the platform RPC for Thor-owned AI usage records.
- [x] Move ERP readiness to its owned database plus existing Redis check; release its DB pool on shutdown.
- [x] Verify ERP internal-token state through direct verifier tests and an ASGI integration test.
- [x] Run broad ERP API, worker, webhook, AI usage, and database-runtime regressions after fixing the four first-run failures: `.venv/bin/python -m pytest -q -o asyncio_mode=auto MAPstore/tests/test_commerce_database_runtime.py backend/tests/test_erp_database_runtime.py backend/tests/test_erp_api.py backend/tests/test_inventory_integrity.py backend/tests/test_erp_product_integrity.py backend/tests/test_erp_reliability.py backend/tests/test_fulfillment_saga.py backend/tests/test_erp_event_triggers.py backend/tests/test_erp_ai_usage.py backend/tests/test_erp_mcp.py backend/tests/test_erp_storefront_client.py backend/tests/test_shop_erp_customer_projection.py backend/tests/test_erp_website.py backend/tests/test_erp_crm.py backend/tests/test_openapi_webhooks.py backend/tests/test_stripe_webhook_receipts.py backend/tests/test_payment_webhook_normalize.py backend/tests/test_waffo_webhook.py --disable-warnings` → 216 passed, 11,316 warnings in 547.21s.
- [x] Re-run strict import/artifact audits and `git diff --check`: strict audits still exit 1 (669 Python import violations, 76 artifact/deployment violations); `git diff --check` exits 0. `compileall` for the four Commerce services and core exits 0.

This plan completes only the four Commerce domains' runtime database-session ownership. Commerce identity/revocation, shared ORM Base, Alembic history, Docker image execution, and public traffic remain later gates in the approved hard-split design.
