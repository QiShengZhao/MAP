# ERP account separation — 2026-09-09

Status: deployed to the existing production server 45.207.195.102; final production acceptance passed (69 checks).

## Account contract

| Account | Identity source | Store operations | Management | Support |
| --- | --- | --- | --- | --- |
| Platform manager | Current User.is_platform_admin | Denied, even if also a tenant owner | Global categories, reviews, content, read-only orders, platform governance | Fixed platform scope |
| Self-operated operator | Non-platform-manager membership of canonical Tenant.slug=platform | Canonical self store only | Denied | Self store only |
| Merchant | Non-manager without self-store membership | Own memberships only | Denied | Current own store |

Platform manager classification takes precedence over membership. Adding a self-store membership does not let a manager operate it. No account is promoted or rebound by this change. The user identified `3422878391@qq.com` as the self-store account. An earlier user screenshot showed that account as a platform administrator; inspect live state and establish the separately designated management account before removing its management privilege. Public account creation cannot take the reserved tenant slug.

`POST /v1/auth/erp-session` exchanges a valid session for an ERP session with an authoritative account type and a restricted store list. It selects the self store automatically for a self-operated account whose generic login initially selected a personal tenant. A requested store must be in that account's allowed set. The endpoint uses the existing refresh rate limiter. Generic buyer login and Agent accounts retain their existing entry points.

ERP, Catalog governance and Support operator authentication resolve current identity through the authenticated internal Platform RPC. The resolver scopes its cross-tenant membership lookup and explicitly clears service RLS context before restoring the active tenant. It never reads commerce tables. ERP tenant endpoints reject managers, with one GET-only exception for product compliance evidence used during platform review. Legacy support paths preserve personal buyer access but remove seller privileges when a self-store account is in a different tenant. Direct platform self-product writes, coupons, purchase orders and order fulfillment/refund writes are blocked.

The frontend does not mount operational routes based on localStorage claims alone. Failed verification provides retry/logout. Manager navigation, search, home and support are distinct; removed legacy tabs cannot mount their operational panels. Query data is cleared on identity changes; a same-identity token refresh keeps the current work area mounted.

## Verification commands

```sh
PYTHONPATH=backend:backend/tests:. .venv-test/bin/python -m pytest backend/tests/test_erp_account_boundary.py backend/tests/test_support_desk.py backend/tests/test_support_buyer.py backend/tests/test_platform_commerce_contract.py --no-cov -q
PYTHONPATH=backend:backend/tests:. .venv-test/bin/python -m pytest backend/tests/test_db_boundaries.py --no-cov -q
JSDOM_MODULE=/tmp/map-support-dom/node_modules/jsdom node MAPstore/webfront/scripts/verify-erp-accounts.cjs
JSDOM_MODULE=/tmp/map-support-dom/node_modules/jsdom node MAPstore/webfront/scripts/verify-support-desk.cjs
npm --prefix MAPstore/webfront run build:erp
git diff --check
```

Results: 24 HTTP/contract tests plus 21 service boundary tests passed. Frontend checks passed for server identity overriding cached admin claims, distinct navigation, self/merchant/manager login bootstrap, closed access on identity failure, and query cache clearing. Existing Support DOM checks cover drafts, send retry, notes, templates and request scope. ERP build passed. Tests use isolated domain databases and mocked remote transport, not production accounts. These local tests are separate from the production acceptance recorded below.

The boundary check found the previously added Support schema helper importing Support ORM from Platform runtime. It was moved unchanged to the Support service and its migration/test/release callers were updated. No new schema migration is required by ERP identity separation.

## Production release and verified gates

- Release: `/opt/map/releases/erp-accounts-20260909` on the existing server; the screenshot's other server was not used.
- API image: `map-api:erp-accounts-20260909-r2`. ERP/Support/Catalog images: `map-{erp,support,catalog}:erp-accounts-20260909`.
- Patched exact running service sources and pinned image bases, retaining unrelated production code. Upload/source hashes were checked before build and rollout.
- Created the explicitly requested separate manager with a management workspace and no password, verified real public management access, then removed the self account's management flag and set its immediate denial marker. No emails were sent. Existing self-store ownership was retained.
- Updated API `PLATFORM_ADMIN_EMAILS` to the new manager, so future automatic admin registration follows the assigned account boundary.
- Preserved prior compose/images and immutable frontend chunks; held the release lock and checked expected source/image/config state. Rollback restored old images and the original self-account manager flag during the first failed acceptance attempt, while retaining the newly authorized manager.
- The first attempt exposed a pre-existing public readiness redirect (`/readyz` → `/erp/readyz` or `/admin/readyz`). It was fixed in the API host-routing allowlist; the gate still requires direct HTTP 200 with JSON `ok=true`. Four regression tests cover readiness passthrough and unchanged SPA redirects.
- Final acceptance: **69 checks**, covering `self_operated`, `platform_manager`, and an existing `merchant`; valid ERP sessions, own-store reads, denied platform/other-store access, fixed support scopes, governance reads, forbidden legacy writes, anonymous denial, frontend hashes/deep links, and six health/readiness checks. Verification sessions were issued by Platform for actual database identities, kept out of logs, and revoked afterward. No business data or customer messages were written by these checks. Actual OTP mailbox delivery was not exercised.
- Exact before/after container comparison confirmed only API, ERP, Support and Catalog changed. Agent, workers, scheduler, Order and other services were unchanged.

[Production acceptance evidence](evidence/20260909-erp-accounts/production-verification.json). [Release scripts](erp-accounts-20260909/rollout.sh) are one-time procedures tied to captured production bases and account assertions, not generic redeployment commands. The early streamed-shell attempt was resumed with child stdin closed; the final rollback handler exits nonzero so failed gates cannot continue to completion.

Additional local verification:

```sh
PYTHONPATH=backend:backend/tests:. .venv-test/bin/python -m pytest backend/tests/test_subdomain_readiness.py --no-cov -q
JSDOM_MODULE=/tmp/map-support-dom/node_modules/jsdom node webfront/scripts/verify-admin-login.cjs
npm --prefix webfront run build:console
```

Total local backend tests: 49; React DOM checks: 3; ERP and Admin builds passed. Users should refresh and sign in again after the account handover. The new platform manager uses email-code login in Admin or ERP; the self-store account retains its existing password and email-code login.
