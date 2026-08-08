# Shop Modules Into ERP

## Goal

Make ERP the only tenant-level shop operations workbench. Move the six shop
modules currently exposed by the platform admin console into ERP:

- 商品管理
- 采购单
- 商城订单
- 售后审批
- 客服工单
- 优惠券

The platform admin console keeps platform-governance pages only. Its shop
navigation and shop views are removed.

## Design

Existing ERP capabilities remain canonical and are not migrated or duplicated:

- Existing ERP product, inventory, supplier, purchase, listing, fulfillment,
  and statistics pages stay in their current routes and visual system.
- The admin product and purchase pages are not copied. Only shop-specific
  capabilities missing from ERP are added to the relevant existing page.
- ERP adds dedicated tenant-scoped pages for shop orders, after-sale review,
  support tickets, and coupons. Order shipping links to existing fulfillment.
- Missing product-side sub-tools (shipping zones, tax, reviews, and returns)
  are exposed from existing ERP product/after-sale areas without replacing
  current product or purchase workflows.

## Backend Boundary

ERP shop operations use the current authenticated tenant from `AuthContext`.
They must not depend on `require_platform_admin` or `platform_tenant_id`.
Existing `/v1/erp/*` models and services are reused where available; missing
tenant-scoped operations are added under the ERP API boundary with explicit
tenant filters and the existing ERP admin/operator permissions. The legacy
platform purchase-order implementation is not migrated because ERP purchase
already owns that workflow.

Shop order, refund, support, and coupon actions preserve the existing state
machines, stock effects, notifications, and audit behavior. Responses are
shaped for the ERP React client. Existing platform APIs are not used as the
ERP client contract.

## Admin Removal

Remove the six shop links and their view containers from
`backend/app/static/admin/index.html`, and remove their dispatch/render entry
points from the admin shop script. Platform governance routes and APIs remain
available. No redirect from the admin console to shop operations is added.

## Validation

- Backend tests cover tenant isolation, role checks, state transitions, stock
  effects, and existing shop behavior for each migrated module.
- ERP frontend typecheck/build passes.
- Admin static source contains no shop navigation or shop view entry points.
- ERP routes render the six modules and mutations invalidate affected queries.

## Scope Boundary

This change does not remove the buyer-facing `/shopfront/`, shop microservices,
or platform governance functions. It also does not delete legacy platform API
implementations unless a migrated flow no longer needs them.
