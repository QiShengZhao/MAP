"""``agent.domain`` package init — platform + agent ORM models.

Registration point: importing ``agent.domain`` (or any submodule) triggers
this file, which registers all platform/agent authority tables with
``Base.metadata`` so ``create_all`` and migration autogeneration see them.

Agent-specific ``version_models`` before_flush listener is intentionally NOT
imported here.  It is activated only by the Agent runtime entrypoints
(``thor.main`` and ``thor.execution.worker``) so that X applications (e.g.
Commerce) which only reuse platform models do not reverse-activate the Agent
version-snapshot side effect.  The test suite imports it explicitly (see
``integration/legacy/backend_tests/conftest.py``).
"""
# Metric Registry (3I0) is a platform authority.
from thor.domain import metric_models  # noqa: F401
from thor.domain import data_quality_models  # noqa: F401
from thor.domain import report_models  # noqa: F401
# OptimizationJob/Candidate metadata + independent L-X storage guard.
from thor.domain import optimization_models  # noqa: F401
# Experiment Service (3D0/3D1): five authority tables plus permanent holdout.
from thor.domain import intelligence_models  # noqa: F401
from thor.domain import experiment_execution_models  # noqa: F401
# Eval Registry is platform-owned authority data.
from thor.domain import eval_models  # noqa: F401
from thor.domain import dataset_models  # noqa: F401  3E0 Dataset Registry
from thor.domain import model_registry_models  # noqa: F401  3E3 Model Registry
from thor.domain import training_models  # noqa: F401  3E4 Training Platform
from thor.domain import agent_control_models  # noqa: F401  3J0-4 Control Plane
# 3H5 deletion coordination records.
from thor.domain import deletion_ledger_models  # noqa: F401
# 3H5 version-level legal/retention/reference and published-object authority.
from thor.domain import dataset_deletion_governance_models  # noqa: F401
from thor.domain import dataset_publication_request_models  # noqa: F401
# Subscription billing receipts register with PLATFORM metadata atomically.
from thor.domain import billing_webhook_models  # noqa: F401
# Durable cross-execution wait/result facts.
from thor.domain import execution_wait_models  # noqa: F401
# Registered application observations and restart-safe connector cursors.
from thor.domain import connector_models  # noqa: F401
# L-X storage guard — early-fail ORM listener for optimization writes.
# Migrated to agent/governance/ (Phase B).
try:
    from thor.governance import lx_storage_guard  # noqa: F401,E402
except ImportError:
    pass
