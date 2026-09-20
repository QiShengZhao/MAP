# Shop backend integration regression report - 2026-09-11

## Scope

This report records one bounded backend integration pass for T04, T09, T10, T12, T13, T14, T15, T16 and T17. It covers the current shared worktree only and does not claim production readiness.

The exact machine-readable evidence is [evidence.json](/private/tmp/map-shop-backend-integration-20260911/evidence.json).

## Result

- SQLite/API baseline: `149 passed, 3 failed, 0 skipped, 5830 warnings` in `313.92s`.
- SQLite/API after the three test-only contract updates: `150 passed, 2 failed, 0 skipped, 5830 warnings` in `326.04s`.
- SQLite/API after the real Catalog service-mesh fixture setup: `152 passed, 0 failed, 0 skipped, 5991 warnings` in `308.65s`.
- Isolated PostgreSQL group: `11 passed, 0 failed, 0 skipped, 78671 warnings` in `4.38s`.
- Security/tenant/revision group: `43 passed, 0 failed, 0 skipped, 844 warnings` in `68.83s`.
- Historical run-level sum with overlapping files: `203 passed, 3 failed, 0 skipped, 85345 warnings`.

The PostgreSQL attempt made inside the default sandbox was not counted as a business result because local socket access was denied. The identical test command was rerun with restricted local test permission and passed `11/11`. PostgreSQL and T17 were not repeated during the test-only fix pass because they were already green.

## Historical failures retained

1. `backend/tests/test_fulfillment_saga.py::test_order_rpc_retry_does_not_repeat_committed_stock`

   In the intermediate `150/2` run, the fixture implemented `order_detail` but the test did not yet activate the existing service mesh, so the real Catalog boundary raised `HTTPException 503: catalog RPC unavailable`. The final run connected the test to the existing mesh and passed this behavior assertion.

2. `backend/tests/test_fulfillment_saga.py::test_yunexpress_saga_uses_immutable_receipt_tracking_for_order_shipment`

   The same intermediate `150/2` run stopped at the unavailable Catalog RPC boundary. The final run seeded isolated Product/ProductVariant data and passed through real `POST /internal/catalog/products-brief`, preserving the shipment and immutable receipt assertions.

The refund response-shape failure from the baseline is resolved: the test preserves the original success/status/provider-id and financial/order behavior assertions, and separately asserts the current `reviewed_by`, `reviewed_at` and three-field `audit` contract. It passed in the final `152/0` run.

## Current conclusion

The requested SQLite/API integration combination is green with `152 passed, 0 failed, 0 skipped`. The two saga fixtures use the existing real in-process Catalog service mesh and isolated owner data; no Catalog response is monkeypatched or faked. PostgreSQL and T17 were intentionally not repeated in this pass because they were already green in the same evidence set.

## Warning profile

Warnings are non-failing but substantial, especially in the PostgreSQL scale fixture. The recurring classes are `datetime.utcnow()` deprecations, Pydantic v2 config/Field deprecations, Starlette's `python_multipart` pending deprecation, passlib's `crypt` deprecation, and pytest asyncio marks on synchronous tests.

## Test-only change record

Only the two Order client fixtures and real Catalog seed/service-mesh setup in `backend/tests/test_fulfillment_saga.py`, plus the response assertions in `backend/tests/test_refund_money_safety.py`, were changed, with this README entry synchronized. No business code or behavior assertion was removed.

## Delivery boundary

No code, test, migration, configuration, or README was modified by this integration pass. No mock was used to represent a third-party provider, no deployment was performed, and no real payment or refund was initiated. Local SQLite/API and isolated PostgreSQL evidence must not be presented as production evidence.

## Commands

The complete commands, test file lists, exit codes, durations and counts are preserved in the linked JSON evidence. This report intentionally stops after this bounded validation pass; the three failures remain visible for the owning implementation/test workstream.
