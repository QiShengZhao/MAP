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
from app.infra import lx_storage_guard  # noqa: F401,E402

# Commerce ORM models live in MAPstore now.  Import the canonical modules from
# this bootstrap so ``Base.metadata.create_all`` (tests, the initial Alembic
# revision, and local bootstrap tooling) sees the complete schema even when no
# commerce route has been imported yet.  Consumers must import these modules
# from ``MAPstore.backend.domain`` directly; these imports are registration
# side effects only.
from MAPstore.backend.domain import c4_product_model  # noqa: F401,E402
from MAPstore.backend.domain import c5_storefront_models  # noqa: F401,E402
from MAPstore.backend.domain import c6_ugc_models  # noqa: F401,E402
from MAPstore.backend.domain import d3_inventory_integrity  # noqa: F401,E402
from MAPstore.backend.domain import d4_openapi_models  # noqa: F401,E402
from MAPstore.backend.domain import d6_data_transfer  # noqa: F401,E402
from MAPstore.backend.domain import e1_notifications  # noqa: F401,E402
from MAPstore.backend.domain import e2_customers  # noqa: F401,E402
from MAPstore.backend.domain import e3_b2b  # noqa: F401,E402
from MAPstore.backend.domain import e4_apac  # noqa: F401,E402
from MAPstore.backend.domain import erp_models  # noqa: F401,E402
