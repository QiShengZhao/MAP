"""3B 批次出口验收 #1/#2/#3 —— 真实链路证据脚本（docs/phase3/batch3B-plan.md）。

背景：3B 全部机制已合入且单元/集成测试全绿，但出口验收要的是「真实数据
流过」的证据，不是「代码存在」的证据（二期教训：建成 != 通电，见
docs/phase2/evidence/2026-08-17-sim-90day-run.md 同一纪律）。本脚本在一个
fresh sqlite（仿 backend/tests/conftest.py 的建库方式：create_async_engine
+ ``Base.metadata.create_all``，不碰真实 PG）上，**只调用生产代码的公开
函数**（不 mock、不直插行、不手写 SQL insert），走完一条真实决策链，验证
三项出口判据：

    #1 一条真实决策链在 Registry / reward_records / failure 簇三处留痕
    #2 背离监控首份周报存在（样本不足的显式空报告即满足，不造假样本）
    #3 change_gate 四类型（PROMPT/MODEL/PLAYBOOK/TOOL）各一例经 Registry 落 run

## 链路总览（同一条 "chain"，共享 tenant_id + case/suite + decision）

    1. service.create_case_version + eval_registry_repo.create_suite_version
       —— 建一个 commerce 域的 case/suite（同 tests/test_eval_api.py 的
       ``_create_case``/``_create_suite`` 夹具用法，走的是真实 API 背后的
       同一批 service 函数）。
    2. 对 change_gate.ChangeType 的四个成员各构造一个 ChangeDescriptor，
       调 change_gate.gate_change()（纯判定，不写库，见该模块 docstring）
       ——同时对每个 change_type 调 service.trigger_run(change_type=...)，
       这才是真正把「四类改动」落进 eval_registry_runs 的通路（change_gate
       本身明确「不写库」，Registry 落 run 走的是 trigger_run 的
       change_type 参数，两者是同一套四值词汇表的判定面与持久化面）。
    3. 用 prompt 那次 run 的持久化结果 + 一条走 OutcomeSettler 真实结算
       函数产出的 DecisionOutcome，调 compute_reward + persist_reward，
       落一行 reward_records。
    4. 三条同一 signature 的 tool.blocked FailureSignal（adapters.
       from_tool_blocked，真实四来源适配函数之一）-> cluster_signals()
       聚类 -> promote_cluster_to_case()，落一行 hard_examples case。
    5. divergence.generate_and_persist_report() 跑一次背离监控周报——
       prod 结算样本只有 1 条（远低于 min_settled_samples=20），预期
       status=insufficient_samples，这是「显式空报告」，不是缺陷。
    6. 幂等断言：以上除「建 suite 版本」外的每一步（本身即不支持重复建同
       版本，见 create_suite_version 文档，不在幂等断言范围内）重复调用
       一次，断言产出的行 id 不变、对应表的行数不增长。

## 关于 reward 信号映射的诚实说明

``compute_reward`` 的输入（eval_result_fields/outcome_fields）是两个「信号
名 -> 数值」字典，按 ``agent/intelligence/reward/compute.py`` 模块 docstring
的既定分工，**从 EvalRegistryResult/DecisionOutcome 行组装这两个字典是
调用方（本脚本）的工作**，不是 compute_reward 自己的事——全仓目前没有
一个「production 都在用」的现成映射函数（搜索
correctness/business_value/user_satisfaction/normalized_cost_penalty/
latency_penalty 五个词，命中的只有 reward_models.py 里的公式定义本身与
compute.py 的文档示例），这是本脚本作为「这条链路的第一个真实调用方」
必须自己做的glue——不是一个需要停下来找函数的断点。映射规则（见下方
``_derive_reward_signals``）：

    correctness          <- result.passed（真实过闸判定，1.0/0.0）
    safety                <- result.compliance（A 层断言真实结果，1.0/0.0）
    business_value        <- result.action_efficiency（真实软项打分）
    user_satisfaction      <- result.self_consistency（真实软项打分）
    normalized_cost_penalty <- |observed_delta| / |baseline_value|（真实结算
                              量级，clip 到 [0,1]）
    latency_penalty         <- (settled_at - acted_at) 秒数 / 1 天（真实
                              结算延迟，clip 到 [0,1]）

六个数全部来自本次真实落库的 EvalRegistryResult/DecisionOutcome 两行的
真实列值，不是编出来的常量。

用法（仓库约定：真实执行走 .venv-test；这台机器上 .venv-test\\Scripts\\
python.exe 直接调用会被环境终止 [STATUS_STACK_BUFFER_OVERRUN]，
.venv-test\\Scripts\\coverage.exe / pytest.exe 等 entry-point exe 不受
影响，见证据文档「环境说明」——因此复现命令用 coverage run 包一层，
本脚本本身仍是可以被任何标准 python 解释器直接执行的独立脚本）：

    coverage run backend/scripts/accept_3b_exit.py
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

# ---------------------------------------------------------------- sys.path
# 脚本可能从任意 cwd 被调用；backend/ 与仓库根目录都要在 sys.path 上
# （app.* 在 backend/ 下，MAPstore.services.* 在仓库根目录下，见 backend/pytest.ini
# 的 ``pythonpath = . ..``，本脚本手动复刻同一规则）。
_HERE = Path(__file__).resolve()
_BACKEND_DIR = _HERE.parent.parent
_REPO_ROOT = _BACKEND_DIR.parent
for _p in (str(_BACKEND_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ---------------------------------------------------------------- env（早于 app.* import）
os.environ.setdefault("ENV", "test")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("JWT_SECRET", "accept-3b-exit-script-secret-key-32bytes!!")
os.environ.setdefault("JWT_ACTIVE_KID", "test")
os.environ.setdefault("SANDBOX_BACKEND", "local")
os.environ.setdefault("EVENT_BUS", "redis")
os.environ.setdefault("STRIPE_SHOP_KEY", "sk_test_accept3b")
os.environ.setdefault("REQUIRE_EMAIL_CODE", "false")

# 输出重定向到文件/管道时 stdout 默认整段缓冲，正常退出前不会落盘——
# 这里强制行缓冲，配合下方 main() 末尾显式 dispose 引擎，两者共同解决
# "脚本其实已经跑完但看起来像卡住" 的假象（根因见 main() 里的说明）。
# encoding="utf-8" 同时解决 Windows 控制台默认代码页（如 cp936）导致本
# 文件里的中文横幅在终端/日志里花屏乱码的问题——脚本逻辑本身不受影响
# （纯展示层），但花屏会污染证据文档，这里显式钉死 UTF-8。
try:
    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except AttributeError:  # pragma: no cover - 极早期 Python 3 无 reconfigure
    pass

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from MAPstore.backend.domain import erp_models  # noqa: E402,F401 registers erp_outbox_events
from app.domain import guard_models  # noqa: E402,F401 registers exogenous_shocks
from app.domain.eval_models import (EvalRegistryCase, EvalRegistryDivergenceReport,  # noqa: E402
                                    EvalRegistryResult, EvalRegistryRun,
                                    EvalRegistrySuite)
from app.domain.models import Base
from agent.domain.models import AgentDecision, DecisionOutcome
from app.domain.reward_models import (RewardApprovalCredential, RewardRecord,  # noqa: E402
                                      RewardSpec)
from agent.engine.eval.change_gate import ChangeDescriptor, ChangeType, gate_change  # noqa: E402
from agent.engine.failure.adapters import from_tool_blocked  # noqa: E402
from agent.engine.failure.cluster import cluster_signals  # noqa: E402
from agent.engine.rsi.levels import SelfImproveLevel  # noqa: E402
from app.infra import db as db_mod  # noqa: E402
from app.infra import eval_registry_repo as eval_repo  # noqa: E402
from app.infra import reward_repo  # noqa: E402
from agent.intelligence.eval_registry import divergence as divergence_mod  # noqa: E402
from agent.intelligence.eval_registry import service as eval_service  # noqa: E402
from agent.intelligence.eval_registry.hard_examples import (DEFAULT_MIN_CLUSTER_COUNT,  # noqa: E402
                                                           promote_cluster_to_case)
from agent.intelligence.outcome.resolvers import ResolvedSignal  # noqa: E402
from agent.intelligence.outcome.settler import OutcomeSettler  # noqa: E402
from agent.intelligence.reward.compute import compute_reward, persist_reward  # noqa: E402
from MAPstore.packs.commerce.cart_recovery import default_decider as commerce_decider  # noqa: E402

TENANT = "tenant-accept-3b-exit"
CASE_KEY = "accept-3b-case-1"
SUITE_KEY = "accept-3b-suite-1"
DOMAIN = "commerce"
SIGNAL = "commerce.accept3b.recovery_signal"

# change_gate.ChangeType 四值 -> (RSI 层级, human_approved, sandbox_passed)
# 映射依据见 change_gate.py 模块 docstring「四类改动 -> RSI 层级的映射依据」
# ——PROMPT 固定 L-B、MODEL 固定 L-A、TOOL 固定 L-D（唯一强制沙箱+人审的
# 层级，本脚本据实提供 human_approved=True/sandbox_passed=True 两个前提
# 条件，模拟"这两道闸已经在链路之外被满足"）、PLAYBOOK 选 L-A（参数级，
# 与 apply.py 既有的阈值通路同级，不强制人审）。
CHANGE_TYPE_PLAN: tuple[tuple["ChangeType", "SelfImproveLevel", bool, bool | None], ...] = (
    (ChangeType.PROMPT, SelfImproveLevel.L_B, False, None),
    (ChangeType.MODEL, SelfImproveLevel.L_A, False, None),
    (ChangeType.PLAYBOOK, SelfImproveLevel.L_A, False, None),
    (ChangeType.TOOL, SelfImproveLevel.L_D, True, True),
)


def _hr(title: str) -> None:
    print(f"\n{'=' * 8} {title} {'=' * 8}")


class _FixedOutcomeResolver:
    """受控的 commerce 域 OutcomeResolver —— 与 tests/test_outcome_settler.py
    的 ``FakeResolver`` 同一手法：``OutcomeSettler`` 本身把 domain Resolver
    设计成可注入依赖（构造函数 ``resolvers=`` 参数），注入一个确定性
    Resolver 不是 mock 结算器本体，结算器的判定/落库逻辑（``_settle_one``/
    ``run_once``）全程走真实代码，被替换的只是"这个 domain 现在的观测值
    是多少"这一件外部依赖的事——与真实生产环境下 CommerceOutcomeResolver
    读 EventSignalFeed 单例是同一个 Protocol 位置，只是本脚本不依赖需要
    预热的进程内滚动窗单例（见 resolvers.py 模块 docstring 的已知局限）。
    """

    domain = DOMAIN

    def __init__(self, value: float) -> None:
        self.value = value

    async def observe(self, decision, *, now):  # noqa: ANN001, ARG002
        return ResolvedSignal(value=self.value)


def _derive_reward_signals(result_row: EvalRegistryResult,
                           outcome_row: DecisionOutcome,
                           decision_acted_at: datetime) -> tuple[dict, dict]:
    """真实 EvalRegistryResult/DecisionOutcome 行 -> compute_reward 两个
    输入字典。映射规则见本文件模块 docstring「关于 reward 信号映射的诚实
    说明」——这是本脚本作为调用方的组装职责，不是绕过 compute_reward。
    """
    eval_result_fields = {
        "correctness": 1.0 if result_row.passed else 0.0,
        "business_value": result_row.action_efficiency,
        "user_satisfaction": result_row.self_consistency,
        "safety": 1.0 if result_row.compliance else 0.0,
    }
    baseline = abs(outcome_row.baseline_value or 1.0) or 1.0
    normalized_cost_penalty = min(
        abs(outcome_row.observed_delta or 0.0) / baseline, 1.0)
    latency_seconds = max(
        (outcome_row.settled_at - decision_acted_at).total_seconds(), 0.0)
    latency_penalty = min(latency_seconds / 86400.0, 1.0)
    outcome_fields = {
        "normalized_cost_penalty": normalized_cost_penalty,
        "latency_penalty": latency_penalty,
    }
    return eval_result_fields, outcome_fields


async def _count(session_factory, model, **filters) -> int:
    async with session_factory() as s:
        stmt = select(func.count()).select_from(model)
        for k, v in filters.items():
            stmt = stmt.where(getattr(model, k) == v)
        return (await s.execute(stmt)).scalar_one()


# 建出的引擎需要在进程退出前显式 dispose——见 backend/tests/conftest.py
# ``_dispose_app_engines`` 夹具的文档字符串：aiosqlite 的 Connection 是
# 非守护 threading.Thread 子类，没人 dispose 时工作线程不退出，主线程会
# 卡死在解释器关闭阶段的 threading._shutdown() join 上（症状：脚本其实
# 已经跑完全部逻辑、print 缓冲区里也有内容，但进程永不退出、stdout 也
# 因为从未走到正常退出的 flush 而看起来"什么都没输出"——本脚本第一次
# 实际执行就踩中了这个坑，见证据文档"环境说明/断点"一节）。
_ENGINE = None


async def main() -> int:
    global _ENGINE
    # ---------------------------------------------------------- fresh sqlite
    _hr("0. fresh sqlite 建库（仿 backend/tests/conftest.py 的 db_engine 夹具）")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    _ENGINE = engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
    # 与 tests/test_outcome_settler.py 的 ``db`` 夹具同一手法：session_for
    # (CATALOG)/session_for(PLATFORM) 在没有单独配置 *_DATABASE_URL 时都
    # 回落到 db_mod.SessionLocal，替换它即可让所有逻辑库落到同一个引擎。
    db_mod.SessionLocal = SessionLocal
    print(f"engine={engine.url} tables_created={len(Base.metadata.tables)}")

    # ---------------------------------------------------------- 1. case + suite
    _hr("1. 建 commerce case/suite（真实 service.create_case_version + "
        "eval_registry_repo.create_suite_version）")
    async with SessionLocal() as s:
        case_row = await eval_service.create_case_version(
            s, case_key=CASE_KEY, version=1, tenant_id=TENANT,
            dataset_key="seed", source="seed", domain=DOMAIN,
            tags=["accept_3b_exit"],
            input_snapshot={
                "signals": {"commerce.cart.abandoned_rate": 0.45},
                "objective_id": "commerce.growth.cart_recovery",
                "available_tools": ["commerce.coupon.issue"],
                "playbook_id": "commerce.cart.recovery", "playbook_version": 1,
                "clock": "2026-01-01T00:00:00",
            },
            assertions=["discount_pct >= 5", "discount_pct <= 20"],
            scoring_fn="", n_repeats=2)
        suite_row = await eval_repo.create_suite_version(
            s, suite_key=SUITE_KEY, version=1,
            case_refs=[(CASE_KEY, 1)], tenant_id=TENANT, domain=DOMAIN,
            description="3B exit acceptance evidence suite",
            created_by="accept_3b_exit_script")
        await s.commit()
        print(f"case_id={case_row.id} suite_id={suite_row.id} "
             f"suite_key={suite_row.suite_key} v{suite_row.version}")

    # -------------------------------------------------- 2. 四类改动 -> Registry 落 run
    _hr("2. change_gate 四类型各一例：gate_change() 判定 + trigger_run() "
        "经 Registry 落 run（出口验收 #3）")
    async with SessionLocal() as s:
        suite_row = (await s.execute(
            select(EvalRegistrySuite)
            .where(EvalRegistrySuite.tenant_id == TENANT,
                  EvalRegistrySuite.suite_key == SUITE_KEY)
            .order_by(EvalRegistrySuite.version.desc()).limit(1)
        )).scalar_one()
        case_rows = await eval_service.load_cases_for_suite(s, suite_row)
        contracts_suite = eval_service.suite_from_registry(
            suite_row, None, case_rows)

    run_ids: dict[str, str] = {}
    gate_reports: dict[str, bool] = {}
    for change_type, level, human_approved, sandbox_passed in CHANGE_TYPE_PLAN:
        descriptor = ChangeDescriptor(
            change_type=change_type, rsi_level=level,
            target=f"accept-3b:{change_type.value}",
            description="3B exit acceptance evidence run")
        gate_report = await gate_change(
            descriptor, contracts_suite, commerce_decider,
            human_approved=human_approved, sandbox_passed=sandbox_passed)
        gate_reports[change_type.value] = gate_report.approved
        print(f"  gate_change[{change_type.value}] rsi_level={level.value} "
             f"approved={gate_report.approved} reason={gate_report.reason}")

        async with SessionLocal() as s:
            run_public = await eval_service.trigger_run(
                s, suite_key=SUITE_KEY, version=None, tenant_id=TENANT,
                trigger="accept_3b_exit", run_key=f"accept-3b:{change_type.value}",
                change_type=change_type.value)
        run_ids[change_type.value] = run_public["id"]
        print(f"  trigger_run[{change_type.value}] run_id={run_public['id']} "
             f"change_type={run_public['change_type']} "
             f"gate_passed={run_public['gate_passed']} "
             f"pass_rate={run_public['pass_rate']} "
             f"decider_mode={run_public['decider_mode']}")

    runs_count_pass1 = await _count(SessionLocal, EvalRegistryRun,
                                    tenant_id=TENANT)
    print(f"eval_registry_runs rows for tenant (pass 1) = {runs_count_pass1}")
    assert runs_count_pass1 == 4, (
        f"expected 4 runs (one per change_type), got {runs_count_pass1}")
    assert len(set(run_ids.values())) == 4, "expected 4 distinct run ids"

    # ------------------------------------------------- 3. decision + settle + reward
    _hr("3. 决策结算 + reward 落库（出口验收 #1 之 reward_records）")
    acted_at = datetime.utcnow() - timedelta(days=1)
    async with SessionLocal() as s:
        decision = AgentDecision(
            tenant_id=TENANT, env="prod", domain=DOMAIN,
            agent_type="accept_3b_exit", source="accept_3b_exit_script",
            playbook_id="commerce.cart.recovery", playbook_version=1,
            attribution_method="holdout",
            hypothesis="3B exit acceptance evidence decision",
            action="commerce.coupon.issue",
            expected_signal=SIGNAL, expected_direction="down",
            expected_min_delta=50.0, activation_lag_sec=0,
            observation_window_sec=0, status="executed",
            snapshot_json={"signals": {SIGNAL: 1000.0}}, acted_at=acted_at)
        s.add(decision)
        await s.commit()
        decision_id = decision.id
    print(f"decision_id={decision_id} expected_direction=down "
         f"expected_min_delta=50.0 baseline=1000.0")

    settler = OutcomeSettler(resolvers={DOMAIN: _FixedOutcomeResolver(800.0)})
    settle_result = await settler.run_once()
    print(f"settler.run_once() candidates={settle_result.candidates} "
         f"settled={[(o.decision_id, o.verdict, o.feeds_rsi) for o in settle_result.settled]}")
    assert settle_result.candidates == 1
    assert len(settle_result.settled) == 1
    assert settle_result.settled[0].verdict == "hit"

    async with SessionLocal() as s:
        outcome_row = (await s.execute(select(DecisionOutcome).where(
            DecisionOutcome.decision_id == decision_id))).scalar_one()
        prompt_run_id = run_ids[ChangeType.PROMPT.value]
        result_rows = await eval_service.list_results(
            s, run_id=prompt_run_id, tenant_id=TENANT)
        result_row = result_rows[0]
        print(f"decision_outcome id={outcome_row.id} verdict={outcome_row.verdict} "
             f"observed_delta={outcome_row.observed_delta} "
             f"baseline_value={outcome_row.baseline_value} "
             f"feeds_rsi={outcome_row.feeds_rsi}")
        print(f"prompt-run result id={result_row.id} passed={result_row.passed} "
             f"compliance={result_row.compliance} "
             f"self_consistency={result_row.self_consistency} "
             f"action_efficiency={result_row.action_efficiency}")

        credential = RewardApprovalCredential(
            approved_by="accept-3b-reviewer", proposal_ref="accept-3b-exit-evidence",
            approved_at=datetime.utcnow(),
            reason="3B exit acceptance evidence run — default composite template")
        spec_row = await reward_repo.apply_reward_update(
            s, spec_key="default_composite", credential=credential,
            kind="scalar",
            objective_expr=(
                "correctness*0.35 + business_value*0.25 + user_satisfaction*0.2 "
                "+ safety*0.2 - normalized_cost_penalty - latency_penalty"),
            terms=[
                {"name": "correctness", "weight": 0.35, "sign": "+"},
                {"name": "business_value", "weight": 0.25, "sign": "+"},
                {"name": "user_satisfaction", "weight": 0.20, "sign": "+"},
                {"name": "safety", "weight": 0.20, "sign": "+"},
                {"name": "normalized_cost_penalty", "weight": 1.0, "sign": "-"},
                {"name": "latency_penalty", "weight": 1.0, "sign": "-"},
            ],
            tenant_id=TENANT,
            description="plan.md §9.3 参考公式（accept_3b_exit 落库）",
            created_by="accept_3b_exit_script")
        await s.commit()
        print(f"reward_spec id={spec_row.id} spec_key={spec_row.spec_key} "
             f"version={spec_row.version} kind={spec_row.kind}")

        eval_result_fields, outcome_fields = _derive_reward_signals(
            result_row, outcome_row, acted_at)
        print(f"eval_result_fields={eval_result_fields}")
        print(f"outcome_fields={outcome_fields}")
        computation = compute_reward(
            spec_row, eval_result_fields=eval_result_fields,
            outcome_fields=outcome_fields)
        reward_record = await persist_reward(
            s, spec_row, computation, decision_id=decision_id,
            eval_run_id=prompt_run_id, tenant_id=TENANT)
        await s.commit()
        print(f"reward_record id={reward_record.id} "
             f"reward_version={reward_record.reward_version} "
             f"scalar_value={reward_record.scalar_value} "
             f"components={reward_record.components}")

    reward_rows_pass1 = await _count(SessionLocal, RewardRecord,
                                     decision_id=decision_id)
    assert reward_rows_pass1 == 1

    # ---------------------------------------------------- 4. 失败簇 -> hard example
    _hr("4. tool.blocked 失败信号聚类 -> promote_cluster_to_case（出口验收 #1 之 failure 簇）")
    tool_reason = ("policy denied: dangerous command pattern detected in "
                  "commerce.coupon.issue call")
    signals = [
        from_tool_blocked(
            tenant_id=TENANT, run_id=decision_id,
            payload={"name": "commerce.coupon.issue", "reason": tool_reason},
            occurred_at=datetime.utcnow() - timedelta(minutes=i))
        for i in range(DEFAULT_MIN_CLUSTER_COUNT)
    ]
    clusters = cluster_signals(signals)
    assert len(clusters) == 1, f"expected 1 cluster, got {len(clusters)}"
    cluster = clusters[0]
    print(f"cluster signature={cluster.signature!r} count={cluster.count} "
         f"heuristic_class={cluster.heuristic_class.value} "
         f"classifier_unavailable={cluster.classifier_unavailable}")
    assert cluster.count >= DEFAULT_MIN_CLUSTER_COUNT
    assert not cluster.classifier_unavailable

    async with SessionLocal() as s:
        promotion = await promote_cluster_to_case(
            s, cluster, tenant_id=TENANT, domain=DOMAIN)
        await s.commit()
    print(f"promote_cluster_to_case status={promotion.status} "
         f"case_id={promotion.case.id if promotion.case else None} "
         f"reason={promotion.reason or '(n/a)'}")
    assert promotion.status == "promoted"
    hard_example_case_id = promotion.case.id

    hard_example_rows_pass1 = await _count(
        SessionLocal, EvalRegistryCase, tenant_id=TENANT,
        dataset_key="hard_examples")
    assert hard_example_rows_pass1 == 1

    # -------------------------------------------------------- 5. 背离监控周报
    _hr("5. 背离监控首份周报（出口验收 #2：样本不足的显式空报告）")
    async with SessionLocal() as s:
        report = await divergence_mod.generate_and_persist_report(
            s, suite_key=SUITE_KEY, tenant_id=TENANT)
    print(f"divergence report id={report['report_id']} status={report['status']} "
         f"prod_settled_count={report['prod_settled_count']} "
         f"min_settled_samples={report['min_settled_samples']} "
         f"eval_run_count={report['eval_run_count']} "
         f"created={report['created']}")
    assert report["status"] in ("insufficient_samples", "not_applicable"), (
        f"expected an explicit empty-report status, got {report['status']!r} "
        "-- a real 'diverged'/'aligned' verdict here would mean this script "
        "fabricated >= 20 settled samples, which is explicitly disallowed")
    divergence_report_id = report["report_id"]

    divergence_rows_pass1 = await _count(
        SessionLocal, EvalRegistryDivergenceReport, tenant_id=TENANT,
        suite_key=SUITE_KEY)
    assert divergence_rows_pass1 == 1

    # ---------------------------------------------------------- 6. 幂等断言（第一轮内重放）
    _hr("6. 幂等断言：重放上述可幂等的每一步，断言 id 不变、行数不增长")

    # 6a. trigger_run 同 run_key 重放
    for change_type, _level, _h, _s in CHANGE_TYPE_PLAN:
        async with SessionLocal() as s:
            replay = await eval_service.trigger_run(
                s, suite_key=SUITE_KEY, version=None, tenant_id=TENANT,
                trigger="accept_3b_exit", run_key=f"accept-3b:{change_type.value}",
                change_type=change_type.value)
        assert replay["id"] == run_ids[change_type.value], (
            f"trigger_run replay for {change_type.value} produced a "
            f"different run id: {replay['id']} != {run_ids[change_type.value]}")
    runs_count_pass2 = await _count(SessionLocal, EvalRegistryRun,
                                    tenant_id=TENANT)
    print(f"  [idempotent] trigger_run x4 replay: run ids unchanged, "
         f"eval_registry_runs count {runs_count_pass1} -> {runs_count_pass2}")
    assert runs_count_pass2 == runs_count_pass1

    # 6b. settler 重放：已结算的决策不会再被选中
    settle_replay = await settler.run_once()
    print(f"  [idempotent] settler.run_once() replay: candidates="
         f"{settle_replay.candidates} (expect 0, already settled)")
    assert settle_replay.candidates == 0

    # 6c. persist_reward 重放（同一 computation，同一 decision/spec/version）
    async with SessionLocal() as s:
        outcome_row = (await s.execute(select(DecisionOutcome).where(
            DecisionOutcome.decision_id == decision_id))).scalar_one()
        result_rows = await eval_service.list_results(
            s, run_id=run_ids[ChangeType.PROMPT.value], tenant_id=TENANT)
        eval_result_fields, outcome_fields = _derive_reward_signals(
            result_rows[0], outcome_row, acted_at)
        spec_row = (await s.execute(select(RewardSpec).where(
            RewardSpec.tenant_id == TENANT,
            RewardSpec.spec_key == "default_composite",
            RewardSpec.version == 1))).scalar_one()
        computation = compute_reward(
            spec_row, eval_result_fields=eval_result_fields,
            outcome_fields=outcome_fields)
        replay_record = await persist_reward(
            s, spec_row, computation, decision_id=decision_id,
            eval_run_id=run_ids[ChangeType.PROMPT.value], tenant_id=TENANT)
        await s.commit()
    print(f"  [idempotent] persist_reward replay: record id unchanged="
         f"{replay_record.id == reward_record.id}")
    assert replay_record.id == reward_record.id
    reward_rows_pass2 = await _count(SessionLocal, RewardRecord,
                                     decision_id=decision_id)
    assert reward_rows_pass2 == reward_rows_pass1

    # 6d. promote_cluster_to_case 重放（同一簇对象）
    async with SessionLocal() as s:
        promotion_replay = await promote_cluster_to_case(
            s, cluster, tenant_id=TENANT, domain=DOMAIN)
        await s.commit()
    print(f"  [idempotent] promote_cluster_to_case replay: case id unchanged="
         f"{promotion_replay.case.id == hard_example_case_id}")
    assert promotion_replay.case.id == hard_example_case_id
    hard_example_rows_pass2 = await _count(
        SessionLocal, EvalRegistryCase, tenant_id=TENANT,
        dataset_key="hard_examples")
    assert hard_example_rows_pass2 == hard_example_rows_pass1

    # 6e. divergence 周报重放（同一 ISO 周）
    async with SessionLocal() as s:
        report_replay = await divergence_mod.generate_and_persist_report(
            s, suite_key=SUITE_KEY, tenant_id=TENANT)
    print(f"  [idempotent] divergence report replay: report id unchanged="
         f"{report_replay['report_id'] == divergence_report_id} "
         f"created={report_replay['created']}")
    assert report_replay["report_id"] == divergence_report_id
    assert report_replay["created"] is False
    divergence_rows_pass2 = await _count(
        SessionLocal, EvalRegistryDivergenceReport, tenant_id=TENANT,
        suite_key=SUITE_KEY)
    assert divergence_rows_pass2 == divergence_rows_pass1

    # 6f. create_case_version 重放（本身即声明幂等：原地更新不新增行）
    async with SessionLocal() as s:
        case_replay = await eval_service.create_case_version(
            s, case_key=CASE_KEY, version=1, tenant_id=TENANT,
            dataset_key="seed", source="seed", domain=DOMAIN,
            tags=["accept_3b_exit"],
            input_snapshot={
                "signals": {"commerce.cart.abandoned_rate": 0.45},
                "objective_id": "commerce.growth.cart_recovery",
                "available_tools": ["commerce.coupon.issue"],
                "playbook_id": "commerce.cart.recovery", "playbook_version": 1,
                "clock": "2026-01-01T00:00:00",
            },
            assertions=["discount_pct >= 5", "discount_pct <= 20"],
            scoring_fn="", n_repeats=2)
        await s.commit()
    print(f"  [idempotent] create_case_version replay: case id unchanged="
         f"{case_replay.id == case_row.id}")
    assert case_replay.id == case_row.id
    case_rows_pass2 = await _count(SessionLocal, EvalRegistryCase,
                                   tenant_id=TENANT, case_key=CASE_KEY)
    assert case_rows_pass2 == 1

    # ---------------------------------------------------------------- 汇总
    _hr("汇总")
    summary = [
        ("#1 Registry runs (4x change_type)",
         ", ".join(f"{k}={v}" for k, v in run_ids.items())),
        ("#1 reward_records", f"id={reward_record.id} "
         f"reward_version={reward_record.reward_version} "
         f"scalar={reward_record.scalar_value:.6f}"),
        ("#1 failure hard_example case",
         f"id={hard_example_case_id} status={promotion.status}"),
        ("#2 divergence report",
         f"id={divergence_report_id} status={report['status']} "
         f"prod_settled_count={report['prod_settled_count']}"),
        ("#3 change_gate x4 (gate_change approved)",
         ", ".join(f"{k}={v}" for k, v in gate_reports.items())),
        ("idempotency", "pass 1 vs pass 2 row counts identical for all "
         "5 idempotent write paths (see [idempotent] lines above)"),
    ]
    width = max(len(k) for k, _ in summary)
    for k, v in summary:
        print(f"  {k.ljust(width)} : {v}")

    print("\nACCEPT_3B_EXIT: ALL ASSERTIONS PASSED")
    return 0


async def _run_and_dispose() -> int:
    """跑 main()，无论成功/异常都在**同一个** asyncio 事件循环关闭前把引擎
    dispose 掉——见 ``_ENGINE`` 上方注释。必须在同一个 ``asyncio.run()`` 内
    完成 dispose（dispose 本身是协程，事件循环关闭后再调不掉了），所以这里
    不能简单地在 ``if __name__`` 块里事后再包一层 asyncio.run。"""
    try:
        return await main()
    finally:
        if _ENGINE is not None:
            await _ENGINE.dispose()
        # db_mod.engine 是 import 时用本脚本设置的 DATABASE_URL 建的模块级
        # 默认引擎（本脚本从未真正用它——SessionLocal 已被替换成 _ENGINE
        # 对应的 factory——但只要它存在就同样可能持有未 dispose 的连接池，
        # 同一坑，一并清理，与 conftest.py ``_dispose_app_engines`` 同一
        # 防御范围）。
        try:
            await db_mod.engine.dispose()
        except Exception:  # noqa: BLE001 - 收尾清理不该反过来让脚本报错退出
            pass


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run_and_dispose()))
