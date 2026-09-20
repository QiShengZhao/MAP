# Shop backend release final integration regression - 2026-09-11

## Scope and freeze

This is the requested final backend integration regression against the frozen shared worktree. The repair pass modified only `backend/tests/test_shop_tax_api.py` and synchronized `README.md`; it did not modify business code, migrations, configuration, or deployment files. It did not deploy, initiate real payment/refund, call production providers, or use a mock to represent third-party success. The SQLite/API fixtures used the existing real in-process Catalog mesh where the fulfillment paths required it.

The machine-readable evidence is [evidence.json](/private/tmp/map-shop-backend-release-final-20260911/evidence.json). Raw logs are [SQLite/API](/private/tmp/map-shop-backend-release-final-sqlite.log) and [isolated PostgreSQL](/private/tmp/map-shop-backend-release-final-postgres.log).

## Historical baseline before repair

| Group | Exit | Passed | Failed | Skipped | Warnings | Duration | Status |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| SQLite/API | `1` | `264` | `5` | `0` | `8101` | `568.27s` | Failed |
| Isolated PostgreSQL | `0` | `17` | `0` | `0` | `78784` | `7.15s` | Passed |

The PostgreSQL attempt in the default sandbox was not counted as a business result: loopback access failed with `PermissionError: [Errno 1] Operation not permitted`. The identical command and no-secret loopback URL were rerun with controlled local permission and passed `17/17`; that green result was intentionally retained and not repeated in the repair pass.

## Failure location

All five SQLite/API failures are in `backend/tests/test_shop_tax_api.py`:

- `test_order_snapshots_tax_and_charges_via_stripe` at line `172`: the order request returned `422 quote_required` because no `quote_id` was supplied, while the old fixture expected `200`.
- `test_ddu_order_does_not_charge_tax` at line `192`: the same enforced quote gate meant the response had no `order_id`, producing `KeyError` in the legacy follow-up assertion.
- `test_inclusive_pricing_does_not_double_charge` at line `210`: same `quote_required` response and follow-up `KeyError: order_id`.
- `test_resume_pay_keeps_tax_amount` at line `228`: same `quote_required` response and follow-up `KeyError: order_id`.
- `test_order_detail_exposes_tax_breakdown` at line `246`: same `quote_required` response and follow-up `KeyError: order_id`.

The five failures above are preserved as the historical `264/5` baseline. The T12 implementation was not changed.

## Repair and same-scope rerun

Only `backend/tests/test_shop_tax_api.py` was repaired. Each of the five old order scenarios now obtains a real server quote from `GET /v1/shop/quote` and submits its returned `quote_id` with the same `product_id`, destination country, quantity, and currency. No quote ID is hard-coded or synthesized, and no `quote_required` or `not_quoted` gate is weakened.

The current physical-product quote has `brokerage.status=not_quoted`. Therefore all five order attempts correctly assert structured `422 fee_quote_incomplete` before order creation, inventory reservation, or Stripe invocation. The tax facts themselves remain asserted from the real quote response, including DDP, DDU, and tax-inclusive behavior. No successful order is claimed where the server has not produced a complete fee quote.

The same SQLite/API command and the same 31-file collection then completed with `269 passed, 0 failed, 0 skipped, 8111 warnings` in `537.64s`. The rerun log is [SQLite/API rerun](/private/tmp/map-shop-backend-release-final-20260911-rerun-sqlite.log).

## Commands

SQLite/API command:

```bash
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_connector_hardening.py backend/tests/test_payment_provider.py backend/tests/test_payment_webhook_normalize.py \
  backend/tests/test_saved_searches.py backend/tests/test_storefront_schedules.py backend/tests/test_storefront_publishing.py \
  backend/tests/test_shop_tax_api.py backend/tests/test_t12_strict_quote_gate.py backend/tests/test_stripe_webhook_receipts.py \
  backend/tests/test_fulfillment_saga.py backend/tests/test_fulfillment_rules.py backend/tests/test_refund_money_safety.py \
  backend/tests/test_partial_shipping.py backend/tests/test_shop_order_return_requests.py \
  backend/tests/test_platform_review_governance.py backend/tests/test_t14_governance_contract.py \
  backend/tests/test_t14_decision_reason_integrity.py backend/tests/test_t15_exception_observability.py \
  backend/tests/test_t15_exception_business_paths.py backend/tests/test_t15_catalog_search_errors.py \
  backend/tests/test_t16_content_order_attribution.py backend/tests/test_t17_security_headers.py \
  backend/tests/test_t17_observability_contract.py backend/tests/test_security_regressions.py \
  backend/tests/test_auth_security.py backend/tests/test_api_auth.py backend/tests/test_platform_admin_auth.py \
  backend/tests/test_shop_tenant_resolution_reliability.py backend/tests/test_alembic_revision_scan.py \
  backend/tests/test_connector_test_authority.py backend/tests/test_shop_b0_money_leaks.py
```

Isolated PostgreSQL command:

```bash
COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres \
  PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_saved_searches_pg.py backend/tests/test_t09_pg_scale_final.py \
  backend/tests/test_storefront_schedules_postgres.py backend/tests/test_t10_storefront_publish_gate_postgres.py \
  backend/tests/test_t10_storefront_read_consistency_postgres.py \
  backend/tests/test_t10_storefront_preview_security_postgres.py \
  backend/tests/test_t12_landed_cost_consistency_postgres.py \
  backend/tests/test_t14_decision_reason_postgres.py backend/tests/test_t15_transaction_facts_postgres.py \
  backend/tests/test_buyer_review_scope_pg.py
```

## Warning profile

Warnings were not suppressed in the SQLite/API run. They are existing deprecation/test-harness warnings, primarily `datetime.utcnow()`, Pydantic v2 class-based configuration/field APIs, Starlette's `python_multipart` import transition, protobuf APIs, and `pytest.mark.asyncio` on synchronous tests. The warnings do not change the five failure outcomes.

## Coverage and release decision

The run covered T04, T09, T10, T12, T13, T14, T15, T16 and T17 across the requested SQLite/API and local isolated PostgreSQL boundaries. T04 connector/payment and Stripe URL boundaries, T09 search/scale, T10 schedule/publishing concurrency, T12 landed cost and strict quote gate, T13 payment/fulfillment/refund, T14 governance/decision reason/money safety, T15 observability and business search exits, T16 attribution, and T17 security/tenant/revision checks are listed in the evidence manifest.

The repaired local backend groups are green: SQLite/API `269/269`, with the retained isolated PostgreSQL result `17/17`. The previous `264 passed, 5 failed` result remains documented as the pre-repair baseline. Local results are not production evidence; `P=0`. No production deployment, real payment/refund, or Git operation was performed.
