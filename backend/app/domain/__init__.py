"""``app.domain`` 包初始化。

任何 ``from app.domain import ...`` / ``from app.domain.X import ...`` 都会
先执行本文件——这是让「拆到独立模型文件」的新表在**真实运行时**（不只是
测试里靠散落的 ``# noqa: F401`` import）也生效的注册点（见
``docs/phase3/parallel-plan.md`` §3 第 1 条：三期新表一律不进
``models.py``，按 Context 建独立模型文件）。

Agent 专属的 ``version_models`` 监听器不在这里自动加载：否则任何只复用
平台领域模型的 X 应用都会被迫依赖 Agent intelligence。Agent API/Worker
入口负责显式激活该监听器，模型和迁移仍保留在平台共享领域层。
"""
# Metric Registry (3I0) is a platform authority. Import it here so metadata
# creation/runtime startup always registers its tables.
from app.domain import metric_models  # noqa: F401
from app.domain import data_quality_models  # noqa: F401
from app.domain import report_models  # noqa: F401
# OptimizationJob/Candidate metadata is kept available at runtime.  The
# independent L-X storage guard is imported immediately after it so direct ORM
# writes cannot bypass the early-fail boundary (the PostgreSQL migration is the
# authoritative cross-client enforcement).
from app.domain import optimization_models  # noqa: F401
# Experiment Service (3D0/3D1): five authority tables plus permanent traffic
# holdout.  Keep these models importable at application bootstrap so
# ``Base.metadata.create_all`` and migration autogeneration see them.
from app.domain import intelligence_models  # noqa: F401
from app.domain import experiment_execution_models  # noqa: F401
# Eval Registry is platform-owned authority data.  Register it during normal
# platform bootstrap (and before test/create_all metadata snapshots) so
# rejection capture cannot discover the model only after schema creation.
from app.domain import eval_models  # noqa: F401
from app.domain import dataset_models  # noqa: F401  3E0 Dataset Registry
from app.domain import model_registry_models  # noqa: F401  3E3 Model Registry
from app.domain import training_models  # noqa: F401  3E4 Training Platform
from app.domain import agent_control_models  # noqa: F401  3J0-4 Control Plane
# 3H5 deletion coordination records are governance metadata only; importing
# them here makes the durable ledger available to normal runtime bootstrap.
from app.domain import deletion_ledger_models  # noqa: F401
# 3H5 version-level legal/retention/reference and published-object authority.
# This is deliberately separate from immutable DatasetVersion metadata.
from app.domain import dataset_deletion_governance_models  # noqa: F401
from app.domain import dataset_publication_request_models  # noqa: F401
# Subscription billing receipts must register with the PLATFORM metadata before
# application/test bootstrap.  They commit atomically with BillingAccount.
from app.domain import billing_webhook_models  # noqa: F401
from app.infra import lx_storage_guard  # noqa: F401,E402

# Commerce and Agent model registration is deliberately absent here.  The
# platform imports ``app.domain`` during startup and must not load another
# service's implementation or metadata.  Migration/test/service bootstraps
# register their owning models explicitly.
