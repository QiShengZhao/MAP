# Runtime contract alignment implementation plan

> **For agentic workers:** Keep Thor and Commerce source isolated. Implement each task test-first on the current main checkout; do not commit or push without a separate request.

**Goal:** Restore the split applications' public management and payment contracts, then owner-side maintenance and outcome connectivity without reintroducing cross-app imports.

**Architecture:** Commerce gateway verifies live Commerce manager authority before forwarding an explicit allowlist of management paths to Commerce owner APIs with an internal service credential. Thor keeps only its own billing authority and a narrow, remote-only transitional Order payment callback adapter. Each Commerce owner runs its own maintenance tick with a distributed lease. Thor receives observations through a versioned application connector rather than importing Commerce signals. Historical database adoption remains a separate fail-closed release gate.

**Tech Stack:** FastAPI, httpx, SQLAlchemy, Redis, Alembic, pytest, Compose and K8s.

---

### Task 1: Commerce management ingress

**Files:** `MAPstore/gateway/app.py`, `MAPstore/tests/test_gateway.py`, `docker-compose.shop.yml`, `MAPstore/deploy/k8s-shop.yaml`.

- [ ] Add a failing gateway test for allowlisted `/v1/platform` routes, live identity validation, revoked/non-manager denial, exact body/status forwarding, and private-path denial. Run `.venv-test/bin/pytest -q MAPstore/tests/test_gateway.py` and confirm a route/auth failure.
- [ ] Add a gateway-only management adapter using `/v1/auth/validate`; require the live `commerce_admin` and `platform_manager` facts, strip caller-supplied internal headers, and forward only explicit owner paths with a configured nonempty internal token. Route signed provider callbacks independently, preserving raw bytes and signed headers. Add Compose/K8s credential wiring.
- [ ] Re-run gateway tests and check `python3 scripts/check_application_imports.py --root . --strict` and `python3 scripts/check_application_artifacts.py --root . --strict`.

### Task 2: Order payment callback contract

**Files:** `thor/platform/api/routes_billing.py`, `thor/platform/infra/`, `thor/tests/`, `MAPstore/services/shop_order/platform_admin_api.py`.

- [ ] Add failing tests for a missing Order URL (503), Waffo shop confirmation via internal Order API, and Stripe raw-body forwarding with no write retry. Also import Order's main app to expose undefined import-time references.
- [ ] Replace Thor's unbound `order_client` callback use with a narrow remote-only payment adapter; restore any missing Commerce owner imports. Do not re-add a local DB fallback.
- [ ] Run focused billing and Order import tests; verify no Commerce source import in Thor.

### Task 3: Commerce owner maintenance

**Files:** `MAPstore/services/shop_order/`, `MAPstore/services/shop_support/`, `MAPstore/services/shop_catalog/`, their tests and Compose/K8s deployment.

- [ ] Add failing tests showing overdue orders/SLA/automation receive an owner-side tick, only one holder of the distributed lease mutates state, and an unavailable Redis/DB fails closed.
- [ ] Implement owner-owned tick loops using existing owner functions and a bounded lease. Wire startup/shutdown, service-specific configuration and readiness.
- [ ] Run focused owner tests and static boundary checks.

### Task 4: Registered outcome/signal bridge

**Files:** `thor/intelligence/outcome/`, `thor/scheduling/`, `MAPstore/services/shop_catalog/`, their tests and runtime config.

- [ ] Add failing tests for explicit application binding, tenant and environment scope, unavailable signal source leaving decisions unsettled, and idempotent outcome delivery.
- [ ] Implement a versioned HTTP observation contract and registration/worker wiring without importing Commerce pack code into Thor.
- [ ] Run focused settlement and signal tests plus strict boundary scans.

### Task 5: Existing database adoption and deployment gates

**Files:** `thor/alembic/`, `MAPstore/migrations/`, `MAPstore/scripts/`, deployment manifests, release tests.

- [ ] Add failing tests for legacy revision inventory, owner table/identity row reconciliation, unknown revisions and nonempty unversioned DB rejection.
- [ ] Implement explicit dry-run/copy/verify/adopt CLI and deployment preflight; never auto-stamp, rewrite history or delete old data.
- [ ] Exercise empty and historical PostgreSQL restore/cutover in an authorized environment. If unavailable, leave production gate blocked and report exact missing evidence.

### Task 6: Release verification and docs

- [ ] Update root `README.md` with exactly the behavior and known gaps changed here.
- [ ] Run focused and broad tests, strict import/artifact gates, compilation, `git diff --check`, and real service/browser checks where facilities exist.
- [ ] Report separately: local code, container/PG evidence, and production cutover status.
