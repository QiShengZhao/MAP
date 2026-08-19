"""``app.domain`` 包初始化。

任何 ``from app.domain import ...`` / ``from app.domain.X import ...`` 都会
先执行本文件——这是让「拆到独立模型文件」的新表在**真实运行时**（不只是
测试里靠散落的 ``# noqa: F401`` import）也生效的注册点（见
``docs/phase3/parallel-plan.md`` §3 第 1 条：三期新表一律不进
``models.py``，按 Context 建独立模型文件）。

``version_models``（3A0-4）的 ORM 事件监听器（AgentDef/WorkflowDef/Skill
自动落版本）挂在模块导入时的 ``event.listen(...)`` 调用上；如果这个模块
从没被真正导入过，监听器就是死代码——生产环境改一次 AgentDef.instructions
也不会落版本行，只有专门为它写的单测才会「凑巧」导入到。这里显式导入
一次，保证只要应用启动时碰了 ``app.domain`` 下任何东西（几乎所有模块都
会），监听器就已经挂好。
"""
from app.domain import version_models  # noqa: F401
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
