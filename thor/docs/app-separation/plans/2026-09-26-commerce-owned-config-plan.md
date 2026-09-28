# Commerce-Owned Configuration and Nacos Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move Commerce service configuration and Nacos client/registration code into `MAPstore/core` so Commerce no longer imports Thor's settings or Nacos implementation for these responsibilities.

**Architecture:** `CommerceSettings` will expose only settings consumed by `MAPstore`, preserve Commerce's current production security gates, and use explicit `COMMERCE_NACOS_*` variables with a separate `commerce-config` data ID. A local Nacos client and registry will own config fetch and service lifecycle; when Nacos is explicitly enabled, missing/unreachable config fails startup instead of silently using partial defaults. Thor keeps its current configuration and Nacos modules unchanged.

**Tech Stack:** Python 3.12, Pydantic Settings 2, FastAPI lifespan, httpx, pytest, Docker Compose/Kubernetes.

---

### Task 1: Specify the Commerce configuration boundary with tests

**Files:**
- Create: `MAPstore/tests/test_commerce_config.py`
- Create: `MAPstore/tests/test_commerce_nacos.py`

- [x] Test the Commerce settings module's AST has no `thor` or `thor_platform` import.
- [x] Test a fresh `CommerceSettings(_env_file=None)` reads Commerce Nacos values only from `COMMERCE_NACOS_*`, defaults to `commerce-config`, and ignores generic Thor `NACOS_*` variables.
- [x] Test list parsing accepts both valid JSON and the bracketed Compose form `[https://a.example,https://b.example]`.
- [x] Test production settings reject wildcard CORS/hosts, short or default JWT/internal secrets, insecure cookies, invalid Order Stripe webhook secrets, missing Order encryption keys, invalid Order redirect URLs, and a missing ERP supplier webhook secret.
- [x] Test Nacos config responses can override only declared Commerce settings; missing, unreachable, or invalid config raises when `COMMERCE_NACOS_ENABLED=true`, and remote values cannot supply secrets before production validation.
- [x] Test the Commerce registration helper uses `MAPstore.core.config.settings` and a Commerce-owned client, and registers/deregisters the expected service handle.
- [x] Regression-test Nacos naming heartbeats in non-default namespaces, pre-expiry token refresh/auth retry, and service-specific Compose registration names.
- [x] Run the new tests before implementation; expected missing-module failures were observed.

### Task 2: Implement the Commerce-owned settings and Nacos client

**Files:**
- Create: `MAPstore/core/config.py`
- Create: `MAPstore/core/nacos_client.py`
- Create: `MAPstore/core/nacos_registry.py`
- Modify: `MAPstore/core/__init__.py` only if package exports are required.

- [x] Define `CommerceSettings` with 75 currently declared Commerce/transition fields; do not copy Agent-only configuration.
- [x] Preserve Commerce field names/defaults, parse CORS before complex-value decoding, and retain Commerce production hardening checks.
- [x] Define Nacos settings with `validation_alias="COMMERCE_NACOS_*"`; generic `NACOS_*` is not a fallback. Nacos defaults disabled and `NACOS_DATA_ID` to `commerce-config`.
- [x] Implement an HTTPX Commerce Nacos client for config JSON reads and service register/heartbeat/deregister; no Thor import. Config fetch errors are fatal only when Commerce Nacos is explicitly enabled; naming requests use `namespaceId`, and auth tokens refresh using the server-reported TTL with one retry on auth rejection.
- [x] Load only declared non-bootstrap Commerce overrides and revalidate after overlay.
- [x] Implement `register_app`/`deregister_app` against Commerce settings and the Commerce-owned client.
- [x] Run config/Nacos tests and confirm contracts pass.

### Task 3: Switch Commerce runtime consumers and deployment wiring

**Files:**
- Modify all `MAPstore/**/*.py` runtime/configuration consumers importing `thor_platform.config.settings` (currently 57 import locations).
- Modify: `MAPstore/services/shop_catalog/main.py`, `MAPstore/services/shop_order/main.py`, `MAPstore/services/shop_support/main.py`, `MAPstore/services/shop_erp/main.py` to use Commerce Nacos registry.
- Modify: `MAPstore/services/Dockerfile.microservice` to explicitly copy Commerce config/Nacos modules.
- Modify: `docker-compose.yml`, `docker-compose.shop.yml`, `MAPstore/deploy/k8s-shop.yaml`, `.env.example`, and `MAPstore/.env.example` to wire only `COMMERCE_NACOS_*` into Commerce services, with disabled-by-default safe values.
- Modify Commerce-owned configuration tests that currently patch `thor_platform.config.settings` so they patch `MAPstore.core.config.settings` instead; leave Thor-only tests unchanged.
- Modify: `MAPstore/README.md`, root `README.md`, `thor/docs/app-separation/progress.md`, and `thor/docs/app-separation/task_plan.md`.

- [x] Replace only Commerce-owned `settings` imports; Thor modules and shared-client implementations remain untouched.
- [x] Wire the four Shop services to `COMMERCE_NACOS_*`; keep generic `NACOS_*` for Thor and use per-service registration-name override inputs.
- [x] Explicitly copy the new Commerce settings/Nacos modules while retaining and documenting other required Thor runtime files.
- [x] Update docs with remaining cross-runtime dependencies and open strict import/artifact gates.

### Task 4: Verify and record the slice

- [x] Run all Commerce unit tests and focused Commerce API/deployment tests affected by settings ownership.
- [x] Run `.venv/bin/python -m compileall -q MAPstore/core MAPstore/services MAPstore/backend/platform_services MAPstore/scripts`.
- [x] Run both strict application boundary gates; record 603 import violations and 76 artifact/deployment violations without weakening either gate.
- [x] Run both Compose config validators with non-production placeholder values, parse the Shop K8s YAML, run `git diff --check`, inspect changes, and update root README.
- [x] Do not claim full Thor/Commerce separation: ORM/Alembic, Redis, observability, authentication, service clients, and production image/database validation remain separate gates.
