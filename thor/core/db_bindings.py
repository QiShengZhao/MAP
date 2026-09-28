"""Thor-owned table → logical database registry; Commerce is never local."""
from __future__ import annotations

PLATFORM = "platform"   # AI Agent 平台 + 身份 + 计费 + 风控
AGENT_CONTROL = "agent_control"  # Agent integration/control-plane authority
# Legacy transport identifiers remain for HTTP adapters, not DB sessions.
CATALOG = "catalog"
ORDER = "order"
SUPPORT = "support"
ERP = "erp"

LOGICAL_DBS: tuple[str, ...] = (PLATFORM, AGENT_CONTROL)

# Commerce ownership is declared independently in MAPstore/core/db_bindings.py.
TABLE_DB: dict[str, str] = {
    # ---------------- platform ----------------
    "tenants": PLATFORM,
    "users": PLATFORM,
    "tenant_members": PLATFORM,
    "workspaces": PLATFORM,
    "workspace_members": PLATFORM,
    "oauth_identities": PLATFORM,
    "sessions": PLATFORM,
    "messages": PLATFORM,
    "runs": PLATFORM,
    "execution_invocations": PLATFORM,
    "execution_dispatch_outbox": PLATFORM,
    "execution_waits": PLATFORM,
    "run_events": PLATFORM,
    "artifacts": PLATFORM,
    "approval_requests": PLATFORM,
    "usage_records": PLATFORM,
    "tenant_policies": PLATFORM,
    "skills": PLATFORM,
    "agent_defs": PLATFORM,
    "run_states": PLATFORM,
    "session_summaries": PLATFORM,
    "memory_items": PLATFORM,
    "sandbox_sessions": PLATFORM,
    "billing_accounts": PLATFORM,
    # Waffo subscription idempotency must commit with BillingAccount.  Shop
    # payment webhook receipts remain ORDER-owned processed_webhook_events.
    "billing_webhook_receipts": PLATFORM,
    "api_keys": PLATFORM,              # new-api 调用密钥（一租户多 key）
    # 批次 D · D5：agent 服务账号是身份域，随平台库（鉴权在平台会话）。
    "agent_service_accounts": PLATFORM,
    "usage_report_cursors": PLATFORM,
    # RSI 部署史（二期收口批次）：pacing 的两条限速规则要读的历史，随
    # 平台库——RSI 是引擎/平台级治理概念，不属于任何单一业务域。
    "rsi_deployment_records": PLATFORM,
    # 版本表（3A0-4，P4 不可追溯项）：AgentDef/WorkflowDef/Skill 更新时
    # 自动落版本行 + Playbook YAML 加载态的持久化 Authority。随平台库——
    # 与它们各自的主表同库同性质，不属于任何业务域。
    "agent_versions": PLATFORM,        # lane P 3A0-4
    "workflow_versions": PLATFORM,     # lane P 3A0-4
    "skill_versions": PLATFORM,        # lane P 3A0-4
    "playbooks": PLATFORM,             # lane P 3A0-4
    # GuardTarget 持久化（3A0-8b）：随平台库——与 rsi_deployment_records/
    # eval_registry_* 同性质，RSI 守护指标是引擎/平台级治理概念，不属于
    # 任何单一业务域。写方是 packs/commerce 各 round 文件（各自开
    # session_for(PLATFORM)），读方是 scheduling.guard_metrics_job 定时器
    # （同样 session_for(PLATFORM)）。
    "guard_targets": PLATFORM,         # lane P 3A0-8b
    # Metric Registry is platform-wide; tenant/env are query dimensions, not
    # registry storage columns.
    "metric_specs": PLATFORM,          # lane P 3I0
    "metric_versions": PLATFORM,       # lane P 3I0 append-only history
    "risk_rules": PLATFORM,
    "risk_incidents": PLATFORM,
    "workflow_defs": PLATFORM,       # 编排定义/运行记录/节点执行 + MCP 连接
    "workflow_runs": PLATFORM,
    "workflow_node_runs": PLATFORM,
    "mcp_server_defs": PLATFORM,
    # ERP Agent 编排：随 ERP 域（访问方全部在 shop_erp，ERP 会话）
    # Agent 决策/结果由 Agent 内部 API 持久化，随 PLATFORM 权威库；ERP
    # 只能通过 AgentClient RPC 写入，不能用自身会话直写这些模型。
    "agent_decisions": PLATFORM,
    "decision_outcomes": PLATFORM,
    # Outcome and its delivery intent commit atomically on PLATFORM; a
    # retrying DTO-only relay hands the event to the ERP-owned outbox.
    "decision_outcome_event_outbox": PLATFORM,
    "thor_connector_checkpoints": PLATFORM,
    "thor_signal_observations": PLATFORM,
    "version_operation_outbox": PLATFORM,
    # 外生冲击持久化（3A0-8b，顺手处理 settler.py 同款"零调用方"问题）。
    # 概念上与 guard_targets 同属治理概念，但**唯一读方**
    # （intelligence.outcome.settler._active_shock）与决策结算同属平台治理
    # 事务，因此随 PLATFORM，避免结算器跨库读取权威输入。
    "exogenous_shocks": PLATFORM,       # lane P 3A0-8b
    # 轨迹归档由 backend/app/scheduling/scheduler.py 的平台会话写，故随平台。
    "agent_trajectories": PLATFORM,
    "eval_cases": PLATFORM,
    # EvalRegistry 持久化模型层（三期批次 3B0-1，app.domain.eval_models）：
    # 11 实体合并落成的 6 张表，全部随平台库——Eval 是引擎/平台级治理
    # 概念（RSI 门禁 + 人类改动回归床 + Domain Pack 校验），不属于任何
    # 单一业务域，判定权威仍是 agent.engine.contracts.Score.gate()。
    "eval_registry_suites": PLATFORM,      # lane P / 3B0-1
    "eval_registry_cases": PLATFORM,       # lane P / 3B0-1
    "eval_registry_evaluators": PLATFORM,  # lane P / 3B0-1
    "eval_registry_runs": PLATFORM,        # lane P / 3B0-1
    "eval_registry_results": PLATFORM,     # lane P / 3B0-1
    "eval_registry_thresholds": PLATFORM,  # lane P / 3B0-1
    # Eval-prod 背离监控周报（三期批次 3B2-1，app.domain.eval_models.
    # EvalRegistryDivergenceReport）：判定读取跨 CATALOG（agent_decisions/
    # decision_outcomes）与 PLATFORM（eval_registry_runs）两库，但判定
    # 结论本身随 PLATFORM——与上面六张 eval_registry_* 表同一治理概念，
    # 见该模型 docstring。
    "eval_registry_divergence_reports": PLATFORM,  # lane P / 3B2-1

    # RewardSpec（三期批次 3B3-1，app.domain.reward_models）：Evaluation 与
    # Reward 分离（§13）——Reward 是优化算法用的目标信号，与 Eval 同性质
    # 随平台库（引擎/平台级治理概念,不属于任何单一业务域）；改动整表都是
    # L-X 禁改区（ADR-10，见 agent.engine.rsi.guard.ProtectedResource.
    # REWARD_SPEC），唯一合法写入通路是 app.infra.reward_repo.
    # apply_reward_update。
    "reward_specs": PLATFORM,              # lane P / 3B3-1

    # RewardRecord（三期批次 3B3-2，app.domain.reward_models）：Reward 计算
    # 窄通路的落点——EvalResult + DecisionOutcome → reward → reward_records。
    # 随平台库，与 reward_specs/eval_registry_* 同性质（引擎/平台级治理，
    # 不属于任何单一业务域）。这是 D 线 3I 建 fact_rewards 前的 PG 暂存
    # （与 3B4-3「Hard Example 先落 PG 待迁清单」同精神），唯一合法写入
    # 通路是 agent.intelligence.reward.compute.persist_reward。
    "reward_records": PLATFORM,            # lane P / 3B3-2

    # AnnotationTask（三期批次 3B5-1，app.domain.annotation_models）：标注
    # 任务分发/领取/提交，随平台库——标注员是平台侧人力，任务与
    # eval_registry_*/reward_* 同性质（引擎/平台级治理概念，不属于任何
    # 单一业务域），score/label 提交联动写 eval_registry_results（同库，
    # 见该模型 docstring）。
    "annotation_tasks": PLATFORM,          # lane P / 3B5-1

    # PreferencePair（三期批次 3B5-3，app.domain.preference_models）：
    # Preference Pool 暂存表（PG 待迁 3E Dataset Registry 清单，与
    # reward_records/annotation_tasks 同精神），随平台库——两条入池通路
    # （auto_rejection/human_annotation）产出的都是治理/评测侧概念，不属于
    # 任何单一业务域，origin_case_id/origin_task_id 分别指向同随 PLATFORM
    # 的 eval_registry_cases/annotation_tasks（见该模型 docstring）。
    "preference_pairs": PLATFORM,          # lane P / 3B5-3

    # LineageEdge（三期批次 3A6-1，app.domain.lineage_models，ADR-22）：
    # 通用血缘边表，随平台库——与 eval_registry_*/reward_*/guard_targets
    # 同性质（治理/可观测性概念，不属于任何单一业务域）。src_id/dst_id
    # 裸字符串、不建物理外键（血缘链横跨全部逻辑库与未来 Doris/Lake，见
    # 该模型模块 docstring）。已知限制：首批写入方①
    # （intelligence.outcome.settler._backfill_trajectory）经 CATALOG 会话
    # 写入本表——分库前物理上仍是同一个库，安全；分库当天需连带收敛（与
    # guard_targets/exogenous_shocks 等既有「暂时同库」先例同一处境）。
    "lineage_edges": PLATFORM,             # lane P / 3A6-1

    # OptimizationJob / Candidate（三期批次 3C0-1，app.domain.
    # optimization_models，ADR-12 草案）：统一优化任务与候选实体的落点，
    # 随平台库——与 rsi_deployment_records/reward_records 同性质（引擎/
    # 平台级治理概念，不属于任何单一业务域）。唯一合法写入通路是
    # app.infra.optimization_repo.persist_job；candidate 行含转-4 审计
    # 三要素列（human_confirmed_by/at/role）与 3D 钩子 experiment_id。
    "optimization_jobs": PLATFORM,         # lane E / 3C0-1
    "optimization_candidates": PLATFORM,   # lane E / 3C0-1
    # Experiment Service authority (3D0/3D1), all platform governance data.
    "experiments": PLATFORM,
    "experiment_variants": PLATFORM,
    "experiment_assignments": PLATFORM,
    "experiment_guardrail_metrics": PLATFORM,
    "experiment_stop_conditions": PLATFORM,
    "experiment_holdout_members": PLATFORM,
    "experiment_shadow_decisions": PLATFORM,  # lane P / 3D2
    "experiment_reports": PLATFORM,           # lane P / 3D2
    # Dataset Registry metadata authority (3E0-1).  Dataset bytes stay in the
    # immutable Lake; these four tables are platform governance metadata.
    "datasets": PLATFORM,
    "dataset_versions": PLATFORM,
    "dataset_splits": PLATFORM,
    "dataset_samples": PLATFORM,
    # Model Registry authority (3E3-1): identity/version/evidence/deployment
    # metadata is platform governance data; model bytes remain in the artifact
    # store and are referenced by immutable URIs.
    "models": PLATFORM,
    "model_versions": PLATFORM,
    "model_artifacts": PLATFORM,
    "model_capabilities": PLATFORM,
    "model_benchmarks": PLATFORM,
    "model_costs": PLATFORM,
    "model_providers": PLATFORM,
    "model_deployments": PLATFORM,
    "model_route_policies": PLATFORM,
    # Training metadata authority (3E4-1); execution remains external to the
    # platform process and model bytes remain in the model artifact store.
    "training_jobs": PLATFORM,
    "training_configs": PLATFORM,
    "training_datasets": PLATFORM,
    "training_runs": PLATFORM,
    "training_checkpoints": PLATFORM,
    "training_metrics": PLATFORM,
    "training_artifacts": PLATFORM,

    # 3H5 durable deletion-request coordination.  These are secret-free
    # governance receipts, not the physical PG/Lake/Doris/Dataset targets.
    "deletion_request_ledger": PLATFORM,
    "deletion_layer_ledger": PLATFORM,
    "dataset_version_deletion_governance": PLATFORM,
    "dataset_published_object_inventory": PLATFORM,
    # 0152 durable publication idempotency/replay authority.  It stores only
    # hashes and receipt metadata; Factory sample payloads never enter it.
    "dataset_publication_requests": PLATFORM,

    # 3J0-4 Agent Control Plane authority. ERP/Admin consume contracts/RPC;
    # they must not import these ORM tables directly.
    "agent_control_applications": AGENT_CONTROL,
    "agent_control_capabilities": AGENT_CONTROL,
    "agent_control_data_sources": AGENT_CONTROL,
    "agent_control_connectors": AGENT_CONTROL,
    "agent_control_bindings": AGENT_CONTROL,
    "agent_control_access_policies": AGENT_CONTROL,
    "agent_control_audit_events": AGENT_CONTROL,

    # 3I4 数据质量规则/运行/告警：平台治理事实源
    "data_quality_rules": PLATFORM,
    "data_quality_runs": PLATFORM,
    "data_quality_alerts": PLATFORM,
    # 3I6-2 report definitions are Thor data-platform state, not Shop Support.
    "report_subscriptions": PLATFORM,
}


def db_of(target) -> str:
    """取某张表 / 某个 ORM 模型所属的逻辑库。

    Unknown tables are rejected; they may belong to another application.
    """
    name = getattr(getattr(target, "__table__", None), "name", None) \
        or getattr(target, "__tablename__", None) \
        or str(target)
    if name not in TABLE_DB:
        raise ValueError(f"table is not Thor-owned: {name}")
    return TABLE_DB[name]


def tables_of(db: str) -> tuple[str, ...]:
    if db not in LOGICAL_DBS:
        raise ValueError(f"unknown logical db: {db}")
    return tuple(sorted(t for t, d in TABLE_DB.items() if d == db))
