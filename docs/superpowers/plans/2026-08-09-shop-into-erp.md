# Shop Modules Into ERP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make ERP the only tenant-scoped entry for shop operations while preserving all ERP functionality that already exists.

**Architecture:** Keep the existing ERP product, inventory, supplier, purchase, listing, fulfillment, and statistics routes unchanged. Add tenant-scoped shop APIs and React pages only for missing shop operations, and remove all six shop entries from the legacy platform-admin UI. Reuse existing order, refund, RMA, support, coupon, carrier, and notification services for business effects instead of changing the buyer-facing shop flow.

**Tech Stack:** FastAPI, SQLAlchemy async, pytest/httpx, React 18, TypeScript, React Query, React Router, Tailwind CSS.

---

## File Map

- Modify `services/shop_erp/api.py`: add tenant-scoped ERP shop endpoints for orders, refunds, support operations, coupons, and any shop-only catalog tools not already covered by ERP.
- Modify `services/shop_support/api.py`: permit the current tenant's owner/admin to operate that tenant's support queue without exposing other tenants.
- Modify `backend/app/static/admin/index.html`: remove the six shop navigation links and view containers.
- Modify `backend/app/static/js/platform.js`: remove shop view dispatch entries so the admin console cannot reach shop pages.
- Modify `webfront/apps/erp/src/api.ts`: add typed client methods and response types for the new ERP shop endpoints.
- Modify `webfront/apps/erp/src/App.tsx`: register only the new missing ERP routes.
- Modify `webfront/apps/erp/src/components/Layout.tsx`: add a clearly labeled shop-operations navigation group without duplicating Products or Purchase.
- Create `webfront/apps/erp/src/pages/ShopOrdersPage.tsx`: tenant order queue, order detail, export, shipping handoff, tracking, and refund action.
- Create `webfront/apps/erp/src/pages/AfterSalePage.tsx`: refund request approval/rejection and existing RMA actions that are not present in ERP.
- Create `webfront/apps/erp/src/pages/SupportPage.tsx`: tenant support queue, ticket detail, claim, reply, template insertion, and status actions.
- Create `webfront/apps/erp/src/pages/CouponsPage.tsx`: coupon CRUD and usage detail.
- Modify `backend/tests/test_erp_api.py` or create `backend/tests/test_erp_shop_modules.py`: tenant isolation and mutation coverage for new ERP endpoints.
- Modify `backend/tests/test_support.py`: tenant-admin support-agent behavior and cross-tenant isolation.
- Modify `webfront/apps/erp/src/pages/ProductsPage.tsx` only if a shop-only catalog control is absent; do not copy the admin product table or replace existing ERP product behavior.

## Task 1: Lock Down the Tenant-Scoped API Contract

**Files:**
- Modify: `services/shop_erp/api.py`
- Modify: `webfront/apps/erp/src/api.ts`
- Test: `backend/tests/test_erp_shop_modules.py`

- [ ] **Step 1: Add failing API tests for tenant isolation and auth.**

  Cover these endpoint shapes:

  ```text
  GET  /v1/erp/shop/orders?status=&q=
  GET  /v1/erp/shop/orders/{id}
  GET  /v1/erp/shop/orders/export.csv
  POST /v1/erp/shop/orders/{id}/refund
  GET  /v1/erp/shop/refund-requests?status=
  POST /v1/erp/shop/refund-requests/{id}/approve
  POST /v1/erp/shop/refund-requests/{id}/reject
  GET  /v1/erp/shop/coupons
  POST /v1/erp/shop/coupons
  PUT  /v1/erp/shop/coupons/{id}
  DELETE /v1/erp/shop/coupons/{id}
  GET  /v1/erp/shop/coupons/{id}/usages
  ```

  Register two tenants, create records in both, and assert that tenant A
  cannot list, read, mutate, refund, export, or inspect coupon usage for
  tenant B. Assert unauthenticated requests return 401 and a member cannot
  perform mutations.

- [ ] **Step 2: Run the focused tests and verify the new contract fails.**

  Run: `pytest backend/tests/test_erp_shop_modules.py -q`

  Expected: FAIL because the `/v1/erp/shop/*` routes do not exist.

- [ ] **Step 3: Implement the minimal tenant-scoped query and mutation handlers.**

  Use `AuthContext.tenant_id` in every query and use the existing ERP operator
  or admin dependency for writes. The implementation must use the existing
  domain helpers for side effects:

  ```python
  query = select(Order).where(Order.tenant_id == auth.tenant_id)
  rr = await db.scalar(select(RefundRequest).where(
      RefundRequest.id == request_id,
      RefundRequest.tenant_id == auth.tenant_id,
  ))
  coupon = ShopCoupon(tenant_id=auth.tenant_id, code=code, ...)
  ```

  Reuse the existing order refund executor, carrier adapter, RMA transition
  guard, coupon validation, mail notifications, and CSV serialization logic.
  Do not call `require_platform_admin`, `platform_tenant_id`, or the legacy
  platform route as the ERP contract.

- [ ] **Step 4: Add TypeScript interfaces and API client methods.**

  Keep `erpApi` methods grouped after existing fulfillment methods. Use the
  response shapes returned by the FastAPI handlers and preserve cents/currency
  as numbers. Add methods for list/detail/export, ship/refund, refund review,
  coupon CRUD/usages, and support endpoints.

- [ ] **Step 5: Run focused backend tests and typecheck.**

  Run: `pytest backend/tests/test_erp_shop_modules.py -q`

  Expected: PASS.

  Run: `npm run typecheck --workspace @map/erp`

  Expected: PASS after the client methods are referenced by pages in later
  tasks; if pages are not yet present, run the repository's existing ERP
  typecheck command after Task 3 instead.

## Task 2: Make Tenant Support Usable From ERP

**Files:**
- Modify: `services/shop_support/api.py`
- Modify: `backend/tests/test_support.py`

- [ ] **Step 1: Add failing tests for tenant support-agent behavior.**

  Assert that a tenant owner/admin can list only tickets from their tenant,
  claim/reply/resolve/close those tickets, and load reply templates. Assert a
  member remains a buyer for their own ticket, cannot resolve it, and cannot
  see another tenant's ticket. Keep platform-admin cross-tenant behavior
  covered by the existing tests.

- [ ] **Step 2: Change agent detection and assignment to tenant scope.**

  Update `_is_agent`, `_visible`, `assign_ticket`, and `list_templates` so a
  tenant admin is an agent only for tickets in the same tenant and assignment
  targets are tenant admins in that tenant. Never broaden a non-platform
  admin query beyond `SupportTicket.tenant_id == auth.tenant_id`.

- [ ] **Step 3: Run support tests.**

  Run: `pytest backend/tests/test_support.py -q`

  Expected: PASS with both tenant-admin and platform-admin cases.

## Task 3: Build the Four Missing ERP Pages

**Files:**
- Create: `webfront/apps/erp/src/pages/ShopOrdersPage.tsx`
- Create: `webfront/apps/erp/src/pages/AfterSalePage.tsx`
- Create: `webfront/apps/erp/src/pages/SupportPage.tsx`
- Create: `webfront/apps/erp/src/pages/CouponsPage.tsx`
- Modify: `webfront/apps/erp/src/App.tsx`
- Modify: `webfront/apps/erp/src/components/Layout.tsx`

- [ ] **Step 1: Add routes and navigation without touching existing ERP routes.**

  Register `/shop-orders`, `/after-sale`, `/support`, and `/coupons`. Keep
  `/products`, `/purchase`, `/fulfillment`, and every other existing route
  unchanged. Add the four links under a `商城运营` section or equivalent
  visual grouping, not duplicate product or purchase links.

- [ ] **Step 2: Implement `ShopOrdersPage` with query/mutation states.**

  Follow `PurchasePage` and `Table`/`Modal` patterns. Include status filter,
  order search, CSV export, order detail, paid-order shipping, tracking detail,
  and refund. After every mutation invalidate the affected `erp` query keys and
  show `useToast` success/error feedback. Paid orders link to the existing
  fulfillment page rather than creating another shipping workflow.

- [ ] **Step 3: Implement `AfterSalePage`.**

  Provide pending/approved/rejected tabs, refund request detail, approve and
  reject actions, and the RMA state actions available in the legacy shop
  workflow when they are not already available in ERP. Confirm destructive or
  financial actions before mutation and display refund/restock effects.

- [ ] **Step 4: Implement `SupportPage`.**

  Provide status tabs, priority/recent sorting, pagination, SLA indicators,
  assignment/claim, ticket thread, template insertion, reply, resolve, close,
  and reopen actions. Closed tickets must not show an active reply control.

- [ ] **Step 5: Implement `CouponsPage`.**

  Provide list, create/edit modal, active state, percent/fixed validation,
  expiry and usage limits, delete confirmation, and usage detail. Use cents for
  fixed discounts and keep display conversion in the page, matching existing
  `fmtMoney` behavior.

- [ ] **Step 6: Add only missing product-side tools if required by the current
  ERP UI.**

  If shipping zones, tax rules, reviews, or returns are not reachable from the
  existing ERP product/after-sale pages, add compact actions or a focused
  settings section there. Do not copy the admin product table, replace
  `ProductsPage`, or add another purchase page.

- [ ] **Step 7: Run the ERP frontend build.**

  Run: `npm run build --workspace @map/erp`

  Expected: TypeScript and Vite build succeed.

## Task 4: Remove Shop From the Admin Entrance

**Files:**
- Modify: `backend/app/static/admin/index.html`
- Modify: `backend/app/static/js/platform.js`
- Test: `backend/tests/test_platform_admin_auth.py` or a focused static-source
  assertion test

- [ ] **Step 1: Add a failing static-source assertion.**

  Assert the admin HTML no longer contains `data-view="products"`,
  `data-view="purchaseorders"`, `data-view="shoporders"`,
  `data-view="aftersale"`, `data-view="support"`, or
  `data-view="coupons"`, and no longer contains the six corresponding
  `view-*` containers.

- [ ] **Step 2: Remove the six links, view containers, and dispatch entries.**

  Keep `overview`, `tenants`, `users`, `runs`, `incidents`, and `gateway`.
  Do not remove platform-governance APIs or the buyer-facing shopfront.

- [ ] **Step 3: Run the focused admin/static tests.**

  Run: `pytest backend/tests/test_platform_admin_auth.py -q`

  Expected: PASS. Run the static-source assertion with the repository's normal
  backend test command if it is added to an existing test module.

## Task 5: Full Verification and Regression Review

**Files:**
- Test: `backend/tests/test_erp_api.py`
- Test: `backend/tests/test_shop.py`
- Test: `backend/tests/test_support.py`
- Test: `backend/tests/test_erp_shop_modules.py`

- [ ] **Step 1: Run all affected backend tests.**

  Run: `pytest backend/tests/test_erp_api.py backend/tests/test_erp_shop_modules.py backend/tests/test_support.py backend/tests/test_shop.py -q`

  Expected: PASS.

- [ ] **Step 2: Run the ERP frontend build again from a clean dependency state.**

  Run: `npm run build --workspace @map/erp`

  Expected: PASS.

- [ ] **Step 3: Inspect the final diff and check for unrelated changes.**

  Run: `git diff --check` and `git status --short`.

  Verify that existing user changes remain untouched, no duplicate product or
  purchase page was introduced, every new API query contains tenant scope, and
  the admin HTML has no shop entry points.
