# Batch 3G L4 local simulation loop verification

Date: 2026-08-24 (Asia/Shanghai)

Status: **PASS (local contract)**. Production deployment is tracked
separately and is not part of this local acceptance.

## Delivered

- `ContinuousL4Loop` composes the existing `ContinuousAutomation` and
  `ControlledPromotionService` authorities.
- Only `sim` scope can enter automatic L4 promotion; `prod` returns
  `manual_review` before candidate, experiment, or promotion mutation.
- The promotion request must exactly match trigger tenant, event, experiment,
  candidate, automatic flag, and L4 policy level.
- A successful exact replay returns the immutable prior result without a
  second candidate, experiment, or promotion mutation.
- Gate denial and malformed authority responses fail closed before promotion.

## Verification

```text
cd backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_l4_loop.py \
  tests/test_continuous_automation.py \
  tests/test_continuous_promotion.py
```

Result: **44 passed, 2 warnings**. The warnings are existing dependency
deprecations.

## Boundary

The default replay store is process-local. Restart durability remains the
responsibility of the existing durable trigger/automation ledger supplied by
the deployment. This evidence does not claim production traffic or a
production promotion.
