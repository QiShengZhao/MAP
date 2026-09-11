# 3C5 Memory/RAG offline optimization seam verification

## Scope

`agent/engine/rsi/memory_rag_optimization_seam.py` is a local-only adapter
over the existing `Runner._emit_retrieval_result`, `MemoryRAGOptimizer`, and
`ContextOptimizer`/`DefaultContextStrategy` seams. It converts the current
`retrieval.result` payload into a secret-free receipt: query and retrieval
scope are hashed, while only memory IDs, confidence scores, run identity and
aware observation time remain available for offline replay.

An independently injected evidence verifier must bind the exact tenant/env
evidence digest before optimization runs. The request then evaluates a frozen
baseline and deterministic candidates for context budget, k, threshold and the
existing `pinned_confidence_recency_v1` ranking. Candidate lineage contains
hashes only. Those offline scores are a candidate objective, never a release
gate: the service constructs the existing canonical `ChangeDescriptor` as
`PLAYBOOK L-C`. This is the closest existing type for a structural
retrieval/context selection-and-composition change (there is no retrieval
ChangeType), and L-C preserves the repository's mandatory human-review rule.

Before invoking `agent.engine.eval.change_gate.gate_change`, the scoped
`memory_rag_reviewer` receipt is revalidated for role, exact candidate scope,
aware timestamp, bounded future skew, and maximum age; its strict approval bit
is passed as `human_approved`. The canonical gate runs its normal full suite
with `include_held_out=True`. The outward receipt is only a secret-free
fingerprint/projection of the real `ChangeGateReport`; the report, exact draft,
review object, and identity capability remain service-local. Thus a hand-made
passed dataclass, cloned/cross-service gate, cross-candidate review, stale or
future review cannot create `mode=shadow`. A canonical red result (including a
held-out red) also cannot create shadow. A successful shadow still never alters
Runner configuration or live traffic. Rollback emits the baseline as
`mode=draft` and likewise has no runtime effect.

## Local verification

Run from `backend`:

```bash
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_memory_rag_optimization_seam.py \
  tests/test_3c4_5_6_runner.py \
  tests/test_engine_context.py \
  tests/test_runner_signal_events.py
```

The dedicated seam test uses the real current Runner retrieval emitter rather
than a manually shaped payload. It covers local replay idempotency, baseline
lineage and rollback, canonical-gate green/red and held-out-red results,
service-owned report binding, forged/cross-service receipt rejection,
cross-candidate and stale/future review rejection before eval, missing/
cross-scope/mutated evidence rejection, gate collision, and the explicit
no-Runner-apply invariant.

## Evidence status: PARTIAL

This is in-process offline replay plus an injected evidence verifier. There is
no durable OptimizationJob/candidate ledger, external relevance-label authority,
production evaluator, live retrieval k/threshold injection, real shadow traffic,
or production rollback observation window. The existing Runner injection point
is intentionally not modified: it currently accepts a `ContextStrategy` and
budget, but has no governed dynamic k/threshold authority. Therefore this proof
does not claim a production Memory/RAG optimization loop.
