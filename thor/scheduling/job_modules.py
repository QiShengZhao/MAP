"""各泳道 job 模块的 import 聚合点（parallel-plan §3-4 的落点）。

``registry.py`` 只提供机制（``register(job)``），谁的 job 什么时候真正
登记进注册表，取决于谁的模块被 import 过。``scheduler.py`` 在 W0 之后
只 import 本模块**一次**——本模块负责把「还有哪些泳道挂了定时任务」这件
事从 scheduler.py 搬出来。

之后任何泳道新增一个定时任务：在自己包内建一个模块，顶层调用
``registry.register(Job(...))``（参见 ``guard_metrics_job.py`` 的写法），
再在下面追加一行 import——全程不需要打开 ``scheduler.py``。

导入顺序即注册顺序；background job 之间没有顺序依赖（各自独立
``create_task``），所以这里的顺序目前只影响 tick job（如果未来某条泳道
注册 tick job）的相对位置。
"""
from __future__ import annotations

# P · 3A0-8 · guard_metrics 定时消费器（结项结转-6）。
from thor.scheduling import guard_metrics_job  # noqa: F401
# P · 3A0-5 · Outcome 结算器窄通路（学习链第一断点）。
from thor.intelligence.outcome import settler as outcome_settler_job  # noqa: F401
# P · 3B2-1 · Eval-prod 背离监控周报定时任务。
from thor.intelligence.eval_registry import divergence_job  # noqa: F401
# P · 3B6-1 · 90 天 sim 定期回归定时任务。
from thor.intelligence.eval_registry import sim_regression  # noqa: F401
# P · 3A2-3 · PG→Doris 批同步（decisions/outcomes/版本表→dim/fact；
# 3A7-1 业务域六表→ods_*），分钟级。analytics 包位于 backend/analytics/，
# 独立 agent 部署时不可用（跳过注册）。
try:
    from thor.analytics.ingest import pg_sync  # noqa: F401,E402
except ImportError:
    pass
# P · 3A3-3 · 事件归档 job（run-events + domain-events → map-raw/events/，
# 独立消费组 event-archiver）。flag 默认关，见 app/eventbus/event_archiver.py。
from thor.data.eventbus import event_archiver  # noqa: F401
# P · 3A2-6 · domain-events Avro→JSON 桥接常驻模式（独立消费组
# domain-events-bridge）。flag 默认关。
try:
    from thor.analytics.ingest import domain_events_bridge  # noqa: F401,E402
except ImportError:
    pass
# P · 3A6-2 · PG 明细表清理任务（ADR-21，retention）。flag 默认关，见
# agent/intelligence/governance/retention.py。
from thor.intelligence.governance import retention as retention_sweeper_job  # noqa: F401
# P · 3A6-2 收尾项 · Doris routine load 存活监控。
try:
    from thor.analytics.ingest import routine_load_monitor  # noqa: F401,E402
except ImportError:
    pass
# P · 3I4 · DQ 规则常态检查（规则/结果/告警均持久化）。
from thor.data.analytics import data_quality_job  # noqa: F401
# P · 3I6-2 · 标准报表订阅 → E1 通知 outbox。
from thor.data.analytics import report_subscription_job  # noqa: F401
# M2 · committed WorkflowRun dispatch intent recovery.
from thor.scheduling import dispatch_outbox_job  # noqa: F401,E402
