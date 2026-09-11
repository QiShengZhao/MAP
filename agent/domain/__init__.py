"""``agent.domain`` package init — platform + agent ORM models.

Registration point: importing ``agent.domain`` (or any submodule) triggers
this file, which registers all platform/agent authority tables with
``Base.metadata`` so ``create_all`` and migration autogeneration see them.

Agent-specific ``version_models`` listener is loaded here because agent is
the owning runtime.  X applications that only reuse platform models import
``map_platform`` and register selectively.
"""
# Metric Registry (3I0) is a platform authority.
from agent.domain import metric_models  # noqa: F401
from agent.domain import data_quality_models  # noqa: F401
from agent.domain import report_models  # noqa: F401
# OptimizationJob/Candidate metadata + independent L-X storage guard.
from agent.domain import optimization_models  # noqa: F401
# Experiment Service (3D0/3D1): five authority tables plus permanent holdout.
from agent.domain import intelligence_models  # noqa: F401
from agent.domain import experiment_execution_models  # noqa: F401
# Eval Registry is platform-owned authority data.
from agent.domain import eval_models  # noqa: F401
from agent.domain import dataset_models  # noqa: F401  3E0 Dataset Registry
from agent.domain import model_registry_models  # noqa: F401  3E3 Model Registry
from agent.domain import training_models  # noqa: F401  3E4 Training Platform
from agent.domain import agent_control_models  # noqa: F401  3J0-4 Control Plane
# 3H5 deletion coordination records.
from agent.domain import deletion_ledger_models  # noqa: F401
# 3H5 version-level legal/retention/reference and published-object authority.
from agent.domain import dataset_deletion_governance_models  # noqa: F401
from agent.domain import dataset_publication_request_models  # noqa: F401
# Subscription billing receipts register with PLATFORM metadata atomically.
from agent.domain import billing_webhook_models  # noqa: F401
# L-X storage guard — early-fail ORM listener for optimization writes.
# Migrated to agent/governance/ (Phase B).
try:
    from agent.governance import lx_storage_guard  # noqa: F401,E402
except ImportError:
    pass
