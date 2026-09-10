# 3F Tool Policy Optimization verification

## Scope

`ToolPolicyOptimizer` is a narrow offline orchestration seam. It does not
train a model, install tools, start serving, write a router, or run a shadow
worker. The caller presents an existing completed
`DatasetBuildPublicationReceipt`; an injected dataset authority must return an
exact, same-scope frozen `tool_use` verification receipt. The publication row
count is required to equal the replay window, and a supplied receipt with an
unknown/secret-shaped field is rejected.

The constructor owns the sorted action allowlist, and every request and
PolicyPipeline bandit must match it exactly. The fresh pipeline performs the
existing offline reward/safety/cost/latency OPE. Cost/safety are pre-guardrails:
the lower safety confidence bound must meet the request threshold and the upper
cost confidence bound remain below its cap. Passing that precondition invokes
the repository's canonical `gate_change(candidate.descriptor, EvalSuite,
Decider)`, which forces held-out cases; it is the only RSI admission gate.
The candidate is an existing non-serving MODEL/L-A policy/routing artifact,
not a new tool implementation, so it must not be mislabelled TOOL/L-D. Only
after an approved canonical report does the seam require an exact,
time-bounded human-review receipt. Review scope includes request, actor,
dataset/version/manifest, action list, candidate/policy version, suite and
lineage/replay fingerprint.

Before `PolicyShadowAdapter` can call 3D, the candidate is projected through
the existing `OptimizationJob` and `persist_job` authority, then read back from
`optimization_candidates` with exact tenant/job/candidate/payload scope.
The candidate payload contains a secret-free `tool_policy_governance.v1`
envelope and fingerprint binding tenant/env/request/actor/policy, exact Dataset
id/version/manifest/content hash, allowlist, pipeline replay fingerprint, and
safety/cost thresholds. Existing Job metadata (kind/status/objective/search
space) and the whole candidate payload must also match before durable replay.
The candidate and 3D draft are committed before a submission is returned, so a
fresh optimizer/session can replay the same idempotency key. A changed actor,
dataset manifest, guardrail, or durable candidate payload is rejected before a
second Experiment mutation.

After that gate, the existing `PolicyShadowAdapter` and 3D authority may create
only a `simulation` Experiment draft. The public result is always
`passed=false`, `shadow_observed=false`, and `serving_started=false`; a
successful draft is reported only as pending observation. `prod` requests are
rejected before any authority call, so this seam cannot automatically create
prod/L5 work.

## Local verification

Run from repository root:

```bash
./.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  backend/tests/test_tool_policy_optimizer.py \
  backend/tests/test_policy_pipeline.py \
  backend/tests/test_3f_shadow_adapter.py \
  backend/tests/test_optimization_models.py \
  backend/tests/test_engine_change_gate.py
```

On 2026-08-24 these tests were executed locally in process-window batches:
8 Tool Policy tests, 30 PolicyPipeline/3F shadow-adapter tests, and 26
OptimizationJob persistence/canonical-gate tests passed (64 total). The Tool
Policy cases include canonical visible-red and held-out-red rejections plus
durable cross-session actor/dataset/guardrail replay and payload-conflict
checks. The first two invocations
reported two existing dependency warnings each (Pydantic class config and
Starlette multipart); the OptimizationJob/gate invocation additionally reported
six pre-existing pytest asyncio-marker warnings on synchronous contract tests.

## Evidence status: PARTIAL

The end-to-end assertion uses SQLite for the existing 3D Experiment draft and
injected fake Dataset/review authorities. It does not prove a real Dataset
Registry authorization, HTTP/3J RLS, production OPE data, trainer/GPU,
MinIO/S3, 3D execution observation, Gateway/router, or any production traffic.
