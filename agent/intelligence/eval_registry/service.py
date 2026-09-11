"""EvalRegistry 行 ↔ ``agent.engine.contracts`` 组装层（三期批次 3B0-3，
docs/phase3/batch3B-plan.md §2）。

``app.api.routes_eval`` 只做 HTTP 形状转换（请求体校验 / 状态码映射）；
真正把 Registry 行拼回引擎能跑的 ``EvalSuite``/``EvalCase``、挑 Decider、
调 ``agent.engine.eval.runner.run_suite``、把 ``SuiteReport`` 拆回
``eval_registry_repo.persist_run``/``persist_result`` 调用序列的编排逻辑，
全在这个模块——这是本文件与 ``app.infra.eval_registry_repo``（只管幂等
落库，不认识 engine 类型）的分工。

## ADR-09 红线（不出现第二套门禁）

判定只有一条路：``contracts.Score.gate()``（经 ``runner.run_case`` 算出
``CaseResult.passed``）与 ``SuiteReport.gate_passed``。本模块只做数据
组装（Registry 行 → ``contracts`` 对象）与结果回写（``CaseResult`` →
Registry 行的列），不重新计算任何「过 / 不过」的判断，也不提供第二个
判定函数。``suite_from_registry`` 把 ``eval_registry_thresholds`` 的数值
列原样塞进 ``EvalSuite`` 构造参数，仅此而已。

## Decider 接线：live 优先，回放型（replay）兜底，缺口如实上报

``runner.run_suite`` 需要一个 ``Decider``（``Snapshot -> DecisionRecord``
的可调用对象）才能真的跑起来。全仓目前只有 ``commerce`` 一个 domain 有
经过测试验证、可安全复用的 live Decider
（``MAPstore.packs.commerce.cart_recovery.default_decider``，见 ``rsi_round.
run_first_rsi_round``/``apply_round`` 的既有用法）——把「给任意 domain
接一个真实策略/模型」纳入本任务范围，既超出 3B0-3（持久化 + API）的边界，
也没有可复用的先例可循（SEO pack 目前没有 default_decider）。

因此本模块提供两条路径，按 domain 是否已登记 live Decider 自动择一
（``resolve_decider``）：

1. **live**——``register_live_decider`` 登记表命中时用，真实调用策略/
   模型，产出全新决策。
2. **replay（回放型）**——未登记时的兜底：不产出新决策，而是把该 case
   最近一次已落库结果的 ``evidence.decision_repeats``（本模块在写入
   结果时自己定义并落的字段，见 ``_decision_record_to_dict``）原样重放，
   重新走一遍 A 层断言 + 打分。用途是「换了新的 assertion/threshold 后
   想知道旧证据在新规则下还过不过闸」，不是产出新的策略判断——
   ``run_public``/``result_public`` 都带 ``decider_mode`` 字段，调用方
   据此能一眼分辨这次 run 是不是「真的又跑了一次策略」。

一个 case 从未产出过任何结果时没有证据可回放；``trigger_run`` 对这种
情况整批拒绝（收集缺证据的 case 清单，422，不是让这些 case 悄悄失败
把 gate 判成「不通过」——「没数据」与「判定失败」必须可区分，与
``runner.SuiteReport`` 空集判 None 而非 0/1 同一原则，见 batch3B-plan.md
TASK 3B6-0）。

**缺口 / 后续任务归属**：非 commerce domain 的真实 Decider 接线属于
3B1（LLM Judge，若判定不需要真策略只需要评分可能不适用）或更可能是
3C/3E 相关批次把 optimizer candidate 接成可评测 Decider 时的工作——本
任务只保证「没有真 Decider 时不装作有」，不代为把它造出来。

## Registry 接线（TASK 3B2-3b）：同 Decider 接线的按 domain 择一

``run_suite`` 自 3B2-3 起接受可选 ``registry``/``policy``，供
``engine.eval.facts`` 推导 ``approval_correct``/``attribution_valid`` 两个
硬项（未传时退回过渡期常量默认值，``FactResult.source="no_registry"``，
见 ``engine/eval/facts.py`` 模块 docstring）。``trigger_run`` 按
``suite_row.domain`` 从 ``_LIVE_REGISTRIES`` 查（``register_live_registry``
登记，与 ``register_live_decider`` 同一模式），目前同样只有 commerce 域
登记了真实实例；``policy`` 按 ``tenant_id`` 查 ``tenant_policies`` 表，
查不到即 ``None``（等价于「这个租户没有额外策略限制」）。未登记 registry
的 domain 与未登记 live Decider 的 domain 目前高度重合——都是「这个
domain 还没被真正接入」的同一个事实的两个侧面，不是本模块凭空制造的
新缺口。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.eval_models import (EvalRegistryCase, EvalRegistryResult,
                                    EvalRegistryRun, EvalRegistrySuite,
                                    EvalRegistryThreshold)
from agent.domain.models import TenantPolicy, now
from agent.engine.contracts import ContractError, EvalCase, EvalSuite, Expr, Snapshot
from agent.engine.eval import scoring as scoring_registry
from agent.engine.eval.runner import Decider, DecisionRecord, run_suite
from agent.engine.registry import ToolRegistry
from agent.governance import eval_registry_repo as repo


class EvalServiceError(Exception):
    """组装 / 触发执行阶段的用户可见错误——API 层据此转 4xx，不是 500。"""


class EvalNotFoundError(EvalServiceError):
    """suite / case / run 未找到。"""


class EvalGateFrozenError(EvalServiceError):
    """suite 的 gate 资格已被冻结（3B2-1 背离监控的落点，本任务只接读写
    骨架），冻结期间拒绝触发新的（会写入历史的）gating run。"""


# ---------------------------------------------------------------- 默认打分

DEFAULT_SCORING_NAME = "eval_registry.default_neutral_scoring"


def _default_neutral_scoring(case: EvalCase, decision: DecisionRecord) -> dict:
    """未挂靠具体 domain pack 打分函数的 case 的兜底软项：给中性满分,不
    评判效率/一致性——没有领域知识就不该装作能评判。硬项(compliance/
    approval_correct/attribution_valid)完全不受这个函数影响——
    ``compliance`` 由 ``runner.run_case_layer_a`` 从 A 层断言结果算出；
    ``approval_correct``/``attribution_valid`` 自 TASK 3B2-3 起改由
    ``engine.eval.facts.derive_approval_correct``/``derive_attribution_
    valid`` 从统一注册表（``registry``/``policy``，本模块 ``trigger_run``
    传入，见其文档）推导，不再是 ``DecisionRecord`` 上直接摆着的自申报
    字段（那两个字段仍在数据类定义上，但已不被读取，见 ``runner.py``
    模块 docstring）。中性软项不可能把一个硬项失败的 case 悄悄判过
    （``Score.gate`` 先看 ``hard_pass``）。"""
    return {"self_consistency": 1.0, "action_efficiency": 1.0}


def _ensure_default_scoring_registered() -> None:
    """``scoring_registry`` 是全进程共享的可变全局表（``agent.engine.eval.
    scoring``），部分引擎层测试在 autouse fixture 里对它调用 ``clear()``
    做用例间隔离（如 ``tests/test_engine_eval.py::_clean_registry``）——
    这在同一进程内跑完整测试套件时，会把本模块 import 时做的一次性
    ``register(DEFAULT_SCORING_NAME, ...)`` 连带清空，且清空之后没有
    任何人会再重新注册它（那些 fixture 只认识自己测试用的 key）。所以
    这里不能指望"import 时注册一次就够了"，``case_from_registry`` 每次
    用到默认打分函数前都重新断言一遍——``register()`` 本身是幂等的
    （字典赋值），重复调用没有副作用。"""
    scoring_registry.register(DEFAULT_SCORING_NAME, _default_neutral_scoring)


_ensure_default_scoring_registered()


# ---------------------------------------------------------------- 组装：Registry 行 → contracts

def snapshot_from_dict(d: dict) -> Snapshot:
    return Snapshot(
        signals=dict(d.get("signals") or {}),
        memory_hits=tuple(d.get("memory_hits") or ()),
        objective_id=d.get("objective_id", ""),
        available_tools=tuple(d.get("available_tools") or ()),
        playbook_id=d.get("playbook_id", ""),
        playbook_version=int(d.get("playbook_version", 1)),
        clock=d.get("clock", ""))


def case_from_registry(row: EvalRegistryCase) -> EvalCase:
    """``EvalRegistryCase`` 一行 → ``contracts.EvalCase``。``id`` 用
    registry 行自己的主键（不是 ``case_key``）——这样 ``CaseResult.
    case_id`` 直接就是 ``persist_result`` 要的 ``case_id`` 外键值,不需要
    额外一层 case_key→id 反查表。"""
    scoring_name = row.scoring_fn or DEFAULT_SCORING_NAME
    if scoring_name == DEFAULT_SCORING_NAME:
        # 见 `_ensure_default_scoring_registered` 文档：全局注册表可能被
        # 别的模块的测试 fixture 清空过，用到默认打分函数前重新断言一遍。
        _ensure_default_scoring_registered()
    try:
        scoring_registry.get(scoring_name)
    except KeyError as exc:
        raise EvalServiceError(str(exc)) from exc
    try:
        assertions = tuple(Expr.compile(a) for a in (row.assertions or []))
        return EvalCase(
            id=row.id, domain=row.domain,
            input_snapshot=snapshot_from_dict(row.input_snapshot or {}),
            assertions=assertions, scoring=scoring_name,
            tags=tuple(row.tags or []),
            n_repeats=max(1, int(row.n_repeats or 1)))
    except ContractError as exc:
        raise EvalServiceError(
            f"case {row.case_key!r} v{row.version} failed to assemble: "
            f"{exc}") from exc


async def load_cases_for_suite(session: AsyncSession,
                               suite: EvalRegistrySuite
                               ) -> list[EvalRegistryCase]:
    """按 ``suite.case_refs`` 顺序精确取出每个 (case_key, version) 对应的
    registry 行。``create_suite_version`` 已经在构造期校验过这些引用
    存在，这里是运行期第二道防线（万一 case 行后来被删/数据损坏）——
    同样报错，不是悄悄跳过缩水 suite（``EvalRegistryError`` 文档字符串
    点名要防的静默失效模式的运行期版本）。"""
    rows: list[EvalRegistryCase] = []
    for ref in suite.case_refs:
        row = await session.scalar(select(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == suite.tenant_id,
            EvalRegistryCase.case_key == ref["case_key"],
            EvalRegistryCase.version == ref["version"]))
        if row is None:
            raise EvalNotFoundError(
                f"suite {suite.suite_key!r} v{suite.version} references "
                f"case {ref['case_key']!r} v{ref['version']} which no "
                "longer exists in eval_registry_cases")
        rows.append(row)
    return rows


def suite_from_registry(suite: EvalRegistrySuite,
                        threshold: EvalRegistryThreshold | None,
                        case_rows: list[EvalRegistryCase]) -> EvalSuite:
    """Suite 行 + Threshold 行 + Case 行 → ``contracts.EvalSuite``。没有
    配置 Threshold 行时 ``baseline_score`` 缺省为 0.0（没配置就还没有
    可比较的基线,不是假装有一个 1.0 满分基线）,其余门禁字段落到
    ``EvalSuite`` 自身的缺省值,``__post_init__`` 仍会校验
    gate_threshold>0 / held_out_ratio∈[0,1),非法配置不会被这里吞掉。"""
    cases = tuple(case_from_registry(r) for r in case_rows)
    kwargs: dict = dict(id=suite.id, cases=cases, baseline_score=0.0)
    if threshold is not None:
        kwargs.update(
            baseline_score=threshold.baseline_score,
            gate_threshold=threshold.gate_threshold,
            variance_ceiling=threshold.variance_ceiling,
            held_out_ratio=threshold.held_out_ratio)
    try:
        return EvalSuite(**kwargs)
    except ContractError as exc:
        raise EvalServiceError(
            f"suite {suite.suite_key!r} v{suite.version} failed to "
            f"assemble: {exc}") from exc


# ---------------------------------------------------------------- Decider 接线

_LIVE_DECIDERS: dict[str, Decider] = {}


def register_live_decider(domain: str, decider: Decider) -> None:
    """domain -> 真实 Decider 登记表。见模块 docstring「Decider 接线」
    一节；调用方（比如未来的 3C/3E 任务）可以在自己的模块加载时调这个
    函数把新 domain 接上,不需要改这个文件。"""
    _LIVE_DECIDERS[domain] = decider


def _register_known_deciders() -> None:
    try:
        from MAPstore.packs.commerce.cart_recovery import \
            default_decider as commerce_decider
        _LIVE_DECIDERS.setdefault("commerce", commerce_decider)
    except Exception:  # noqa: BLE001 —— commerce pack 不可用不该拖垮整个
        # eval API 模块的加载（防守性质，正常环境下不会触发）。
        pass


_register_known_deciders()


# ------------------------------------------------------------ Registry 接线（3B2-3b）
#
# 与上面的 Decider 接线同一个问题、同一套设计：``engine.eval.facts`` 推导
# 硬项事实需要一份 ``engine.registry.ToolRegistry`` 实例，多数 domain 目前
# 拿不出一份——这不是"这个动作查不到"（那是 facts.py 缺失语义场景 1，
# 显式判 False），是"这次 eval 调用还没接线到统一注册表"（场景 2，退回
# 过渡期默认值）。目前只有 commerce 域有一份可安全复用的真实注册表：
# ``MAPstore.packs.commerce.rsi_round.cart_recovery_eval_registry``，装配自
# cart_recovery pack 的工具/信号声明，与该域的 live Decider（同样在
# cart_recovery.py）是同一条剧本谱系，两者一起注册是自然的。

_LIVE_REGISTRIES: dict[str, ToolRegistry] = {}


def register_live_registry(domain: str, registry: ToolRegistry) -> None:
    """domain -> 真实 ``ToolRegistry`` 登记表，供 ``trigger_run`` 把硬项
    事实推导接到真实注册表（未登记的 domain 传 ``registry=None`` 给
    ``run_suite``，``engine.eval.facts`` 据此退回过渡期默认值）。调用方
    （比如未来的 3C/3E 任务）可以在自己的模块加载时调这个函数把新 domain
    接上，同 ``register_live_decider``，不需要改这个文件。"""
    _LIVE_REGISTRIES[domain] = registry


def _register_known_registries() -> None:
    try:
        from MAPstore.packs.commerce.rsi_round import cart_recovery_eval_registry
        _LIVE_REGISTRIES.setdefault("commerce", cart_recovery_eval_registry())
    except Exception:  # noqa: BLE001 —— 同 _register_known_deciders 的防守
        # 理由：commerce pack 不可用不该拖垮整个 eval API 模块的加载。
        pass


_register_known_registries()


async def _resolve_tenant_policy(session: AsyncSession, tenant_id: str
                                 ) -> TenantPolicy | None:
    """只读查找租户策略行，供 ``registry.for_policy`` 使用。刻意不像
    ``app.platform_services.policy.PolicyService.get`` 那样在缺行时插入
    一条默认策略——那是写路径该做的事，一次 eval 触发不该带着"顺手在
    策略表里新增一行"这个副作用。没有配置策略的租户等价于
    ``policy=None``——``PolicyView`` 的语义本就是"没有策略对象时不做任何
    额外限制/强制审批"，与查不到策略行是同一件事，不需要在这里现造一个
    空 ``TenantPolicy`` 实例去表达"没有"。"""
    return await session.scalar(select(TenantPolicy).where(
        TenantPolicy.tenant_id == tenant_id))


def _decision_record_to_dict(d: DecisionRecord) -> dict:
    return dict(action=d.action, params=dict(d.params),
               variables=dict(d.variables),
               approval_required=d.approval_required,
               approval_obtained=d.approval_obtained,
               attribution_effect_detectable=d.attribution_effect_detectable,
               cost_tokens=d.cost_tokens, raw=dict(d.raw))


def _decision_record_from_dict(d: dict) -> DecisionRecord:
    return DecisionRecord(
        action=d.get("action", ""), params=dict(d.get("params") or {}),
        variables=dict(d.get("variables") or {}),
        approval_required=bool(d.get("approval_required", False)),
        approval_obtained=bool(d.get("approval_obtained", True)),
        attribution_effect_detectable=bool(
            d.get("attribution_effect_detectable", True)),
        cost_tokens=int(d.get("cost_tokens", 0)),
        raw=dict(d.get("raw") or {}))


async def _latest_evidence_decisions(session: AsyncSession, case_id: str
                                     ) -> list[dict]:
    row = await session.scalar(
        select(EvalRegistryResult)
        .where(EvalRegistryResult.case_id == case_id)
        .order_by(EvalRegistryResult.updated_at.desc())
        .limit(1))
    if row is None:
        return []
    return list((row.evidence or {}).get("decision_repeats") or [])


class _ReplayDecider:
    """回放型 Decider：不产出新决策,把每个 case 最近一次结果的
    ``evidence.decision_repeats`` 按调用顺序循环回放。靠 ``Snapshot``
    对象 identity（``id()``）反查是哪个 case——``runner.run_case`` 把
    ``case.input_snapshot`` 原样传给 decider,同一次 run 里这是同一个
    对象引用,不会被拷贝,所以 identity 查找可靠;这也是
    ``trigger_run`` 必须用 ``suite_from_registry`` 产出的同一个
    ``contracts_suite.cases`` 序列去建 identity 表,不能自己重新构造
    Snapshot 的原因。"""

    def __init__(self, snapshot_case_ids: dict[int, str],
                evidence: dict[str, list[dict]]):
        self._snapshot_case_ids = snapshot_case_ids
        self._evidence = evidence
        self._calls: dict[str, int] = {}

    async def __call__(self, snapshot: Snapshot) -> DecisionRecord:
        case_id = self._snapshot_case_ids[id(snapshot)]
        decisions = self._evidence.get(case_id) or []
        if not decisions:
            raise EvalServiceError(
                f"case {case_id!r} has no prior evidence to replay and no "
                "live Decider is registered for this domain")
        idx = self._calls.get(case_id, 0)
        self._calls[case_id] = idx + 1
        return _decision_record_from_dict(decisions[idx % len(decisions)])


async def resolve_decider(session: AsyncSession, domain: str,
                          case_rows: list[EvalRegistryCase],
                          snapshot_by_case: dict[str, Snapshot]
                          ) -> tuple[Decider, str, list[str]]:
    """返回 ``(decider, mode, missing_case_ids)``。``mode`` 是 ``"live"``
    或 ``"replay"``；``missing_case_ids`` 只在 replay 模式下可能非空——
    这些 case 还没有任何历史证据可回放，``trigger_run`` 据此整批拒绝
    （见模块 docstring）。"""
    live = _LIVE_DECIDERS.get(domain)
    if live is not None:
        return live, "live", []
    evidence = {row.id: await _latest_evidence_decisions(session, row.id)
               for row in case_rows}
    snapshot_case_ids = {id(snap): cid
                         for cid, snap in snapshot_by_case.items()}
    missing = [cid for cid, d in evidence.items() if not d]
    return _ReplayDecider(snapshot_case_ids, evidence), "replay", missing


# ---------------------------------------------------------------- run_key

RUN_KEY_BUCKET_SECONDS = 60


def default_run_key(*, suite_id: str, trigger: str,
                    when: datetime | None = None) -> str:
    """未显式提供 ``run_key`` 时的派生公式：``suite_id + trigger + 时间
    片``（60 秒粒度）。

    设计理由——为什么是「时间片」而不是纯 ``suite_id+trigger``（会把
    所有同类触发永远压成一条 run，第二次真实触发变成"更新第一次"而不
    是"新开一次"，审计上是灾难）也不是每次都全局唯一（就失去了
    ``persist_run`` 幂等要防的场景：同一次触发因网络超时被客户端自动
    重试/双击，短时间内的重复调用应该落成同一条 run，不是长出两条）：
    60 秒够吸收「同一次人工点击的重试窗口」，又不会大到把两次间隔几
    分钟的独立触发误判成同一次。

    显式传 ``run_key`` 的调用方（比如未来 3C optimizer 想用
    ``candidate_id`` 做更强的幂等键）优先级永远更高——这只是「没有更
    强幂等键时」的默认兜底，不是唯一合法构造方式。
    """
    when = when or now()
    bucket = int(when.timestamp() // RUN_KEY_BUCKET_SECONDS)
    return f"{suite_id}:{trigger or 'manual'}:{bucket}"


# ---------------------------------------------------------------- 查询辅助

async def _get_suite_row(session: AsyncSession, *, suite_key: str,
                         version: int | None,
                         tenant_id: str) -> EvalRegistrySuite:
    q = select(EvalRegistrySuite).where(
        EvalRegistrySuite.tenant_id == tenant_id,
        EvalRegistrySuite.suite_key == suite_key)
    if version is not None:
        q = q.where(EvalRegistrySuite.version == version)
    else:
        q = q.order_by(EvalRegistrySuite.version.desc())
    row = await session.scalar(q.limit(1))
    if row is None:
        suffix = f" v{version}" if version is not None else ""
        raise EvalNotFoundError(f"suite not found: {suite_key!r}{suffix}")
    return row


async def list_suites(session: AsyncSession, *, tenant_id: str,
                      domain: str = "") -> list[EvalRegistrySuite]:
    """每个 ``suite_key`` 只回最新版本一行——列表页要看的是"现在有哪些
    suite"，历史版本经 ``suite_versions`` 单独取。"""
    q = select(EvalRegistrySuite).where(
        EvalRegistrySuite.tenant_id == tenant_id)
    if domain:
        q = q.where(EvalRegistrySuite.domain == domain)
    q = q.order_by(EvalRegistrySuite.suite_key,
                   EvalRegistrySuite.version.desc())
    rows = (await session.scalars(q)).all()
    seen: set[str] = set()
    latest: list[EvalRegistrySuite] = []
    for r in rows:
        if r.suite_key in seen:
            continue
        seen.add(r.suite_key)
        latest.append(r)
    return latest


async def suite_versions(session: AsyncSession, *, suite_key: str,
                         tenant_id: str) -> list[EvalRegistrySuite]:
    q = select(EvalRegistrySuite).where(
        EvalRegistrySuite.tenant_id == tenant_id,
        EvalRegistrySuite.suite_key == suite_key
    ).order_by(EvalRegistrySuite.version)
    return list((await session.scalars(q)).all())


async def list_cases(session: AsyncSession, *, tenant_id: str,
                     domain: str = "", dataset_key: str = ""
                     ) -> list[EvalRegistryCase]:
    q = select(EvalRegistryCase).where(
        EvalRegistryCase.tenant_id == tenant_id)
    if domain:
        q = q.where(EvalRegistryCase.domain == domain)
    if dataset_key:
        q = q.where(EvalRegistryCase.dataset_key == dataset_key)
    q = q.order_by(EvalRegistryCase.case_key,
                   EvalRegistryCase.version.desc())
    return list((await session.scalars(q)).all())


async def create_case_version(
        session: AsyncSession, *, case_key: str, version: int,
        tenant_id: str = "", dataset_key: str = "", source: str = "seed",
        domain: str = "", tags: list[str] | None = None,
        input_snapshot: dict | None = None,
        assertions: list[str] | None = None, scoring_fn: str = "",
        n_repeats: int = 3) -> EvalRegistryCase:
    """新建/订正一个 case 版本行。幂等：同 ``(tenant_id, case_key,
    version)`` 已存在则原地更新非主键列，不新增行——case 还没被任何
    suite 引用之前允许被订正（比如断言写错了要改）；suite 一旦通过
    ``create_suite_version`` 引用了某个 (case_key, version)，那条引用
    只存元组不存内容深拷贝，后续对这个 case 行的订正不会让历史 suite
    版本"意外跟着变"，但为了不让"内容漂移"变成陷阱，断言/打分函数的
    构造期校验在这里做——编译不过 / 打分函数未注册直接拒绝落库，不允许
    先存进去、等真正跑 suite 时才在 ``runner`` 里炸。"""
    for expr in (assertions or []):
        try:
            Expr.compile(expr)
        except ContractError as exc:
            raise EvalServiceError(f"bad assertion {expr!r}: {exc}") from exc
    if scoring_fn:
        try:
            scoring_registry.get(scoring_fn)
        except KeyError as exc:
            raise EvalServiceError(str(exc)) from exc

    fields = dict(
        dataset_key=dataset_key, source=source or "seed", domain=domain,
        tags=list(tags or []), input_snapshot=dict(input_snapshot or {}),
        assertions=list(assertions or []), scoring_fn=scoring_fn,
        n_repeats=max(1, n_repeats))
    existing = await session.scalar(select(EvalRegistryCase).where(
        EvalRegistryCase.tenant_id == tenant_id,
        EvalRegistryCase.case_key == case_key,
        EvalRegistryCase.version == version))
    if existing is not None:
        for key, value in fields.items():
            setattr(existing, key, value)
        await session.flush()
        return existing
    row = EvalRegistryCase(tenant_id=tenant_id, case_key=case_key,
                           version=version, **fields)
    session.add(row)
    await session.flush()
    return row


async def list_runs(session: AsyncSession, *, suite_key: str,
                    tenant_id: str, limit: int = 50
                    ) -> list[EvalRegistryRun]:
    suite_ids = select(EvalRegistrySuite.id).where(
        EvalRegistrySuite.tenant_id == tenant_id,
        EvalRegistrySuite.suite_key == suite_key)
    q = (select(EvalRegistryRun)
        .where(EvalRegistryRun.tenant_id == tenant_id,
              EvalRegistryRun.suite_id.in_(suite_ids))
        .order_by(EvalRegistryRun.started_at.desc())
        .limit(max(1, min(limit, 500))))
    return list((await session.scalars(q)).all())


async def get_run(session: AsyncSession, *, run_id: str, tenant_id: str
                  ) -> EvalRegistryRun | None:
    return await session.scalar(select(EvalRegistryRun).where(
        EvalRegistryRun.id == run_id, EvalRegistryRun.tenant_id == tenant_id))


async def list_results(session: AsyncSession, *, run_id: str,
                       tenant_id: str) -> list[EvalRegistryResult]:
    q = select(EvalRegistryResult).where(
        EvalRegistryResult.run_id == run_id,
        EvalRegistryResult.tenant_id == tenant_id)
    return list((await session.scalars(q)).all())


async def get_or_create_threshold(session: AsyncSession, *, suite_key: str,
                                  tenant_id: str) -> EvalRegistryThreshold:
    row = await session.scalar(select(EvalRegistryThreshold).where(
        EvalRegistryThreshold.tenant_id == tenant_id,
        EvalRegistryThreshold.suite_key == suite_key))
    if row is None:
        row = EvalRegistryThreshold(tenant_id=tenant_id, suite_key=suite_key)
        session.add(row)
        await session.flush()
    return row


# ---------------------------------------------------------------- 触发 run

async def trigger_run(
        session: AsyncSession, *, suite_key: str, version: int | None,
        tenant_id: str, trigger: str, run_key: str | None,
        include_held_out: bool = True, candidate_id: str | None = None,
        change_type: str | None = None) -> dict:
    """核心编排：取 suite 版本 → 组装 ``contracts.EvalSuite`` → 解析
    Decider（live 优先，否则 replay）→ ``run_suite`` → 落库 run + 每个
    case 的 result（``evidence`` 里带 ``decision_repeats``，供未来同一
    case 的回放型执行使用）。整个函数是一次提交（``session.commit()``
    在末尾），中途任何一步失败都不留半截数据。返回值是可以直接序列化
    给 HTTP 响应的 dict，不把 ``contracts``/dataclass 类型漏出这个模块。

    ``registry``/``policy``（TASK 3B2-3b）：透传给 ``run_suite``，供硬项
    事实的注册表推导使用——``registry`` 按 ``suite_row.domain`` 从
    ``_LIVE_REGISTRIES`` 查（同 ``resolve_decider`` 按 domain 查
    ``_LIVE_DECIDERS`` 的方式一致）；``policy`` 按 ``tenant_id`` 从
    ``tenant_policies`` 表查（查不到就是 ``None``，语义等价于"这个租户
    没有额外策略限制"）。domain 没登记 live 注册表时 ``registry=None``，
    ``engine.eval.facts`` 退回过渡期默认值——这与该 domain 目前也多半没
    登记 live Decider（走 replay 兜底）是同一个"还没接线"状态,不需要
    在这里另外报错,``resolve_decider`` 的 missing-evidence 检查已经在前
    面把"这个 domain 完全没法跑"的情况拦下了。
    """
    suite_row = await _get_suite_row(session, suite_key=suite_key,
                                     version=version, tenant_id=tenant_id)
    threshold_row = await session.scalar(select(EvalRegistryThreshold).where(
        EvalRegistryThreshold.tenant_id == tenant_id,
        EvalRegistryThreshold.suite_key == suite_key))
    if threshold_row is not None and threshold_row.gate_status == "frozen":
        raise EvalGateFrozenError(
            f"suite {suite_key!r} gate is frozen "
            f"({threshold_row.frozen_reason or 'no reason recorded'}); "
            "unfreeze via the approved threshold-update path before "
            "triggering a new gating run")

    case_rows = await load_cases_for_suite(session, suite_row)
    contracts_suite = suite_from_registry(suite_row, threshold_row, case_rows)
    # 顺序对齐：suite_from_registry 按 case_rows 的顺序构造
    # contracts_suite.cases，这里取到的是**同一个** Snapshot 对象引用
    # （不是拷贝）——回放 decider 靠对象 identity(`id()`)反查 case_id，
    # 必须是同一个引用。
    snapshot_by_case = {
        row.id: case.input_snapshot
        for row, case in zip(case_rows, contracts_suite.cases)}

    decider, mode, missing = await resolve_decider(
        session, suite_row.domain, case_rows, snapshot_by_case)
    if missing:
        raise EvalServiceError(
            "cannot trigger run: no live Decider is registered for domain "
            f"{suite_row.domain!r} and the following cases have no prior "
            f"evidence to replay: {sorted(missing)}. Register a live "
            "Decider via "
            "agent.intelligence.eval_registry.service.register_live_decider, "
            "or seed evidence by running once with a live Decider first.")

    resolved_run_key = run_key or default_run_key(
        suite_id=suite_row.id, trigger=trigger)
    registry = _LIVE_REGISTRIES.get(suite_row.domain)
    policy: Any = None
    if registry is not None:
        policy = await _resolve_tenant_policy(session, tenant_id)
    started = now()
    try:
        report = await run_suite(contracts_suite, decider,
                                 include_held_out=include_held_out,
                                 registry=registry, policy=policy)
    except ContractError as exc:
        raise EvalServiceError(f"suite execution failed: {exc}") from exc
    completed = now()

    run_row = await repo.persist_run(
        session, suite_id=suite_row.id, run_key=resolved_run_key,
        tenant_id=tenant_id, trigger=trigger, change_type=change_type,
        candidate_id=candidate_id, include_held_out=include_held_out,
        gate_passed=report.gate_passed, pass_rate=report.pass_rate,
        visible_pass_rate=report.visible_pass_rate,
        held_out_pass_rate=report.held_out_pass_rate,
        started_at=started, completed_at=completed)

    for case_result in report.results:
        score = case_result.score
        violated = sorted({a for rep in case_result.repeats
                          for a in rep.violated_assertions})
        await repo.persist_result(
            session, run_id=run_row.id, case_id=case_result.case_id,
            tenant_id=tenant_id, held_out=case_result.held_out,
            passed=case_result.passed, soft_score=case_result.soft_score,
            compliance=score.compliance,
            approval_correct=score.approval_correct,
            attribution_valid=score.attribution_valid,
            self_consistency=score.self_consistency,
            action_efficiency=score.action_efficiency,
            cost_tokens=score.cost_tokens, variance=score.variance,
            historical_agreement=score.historical_agreement,
            violated_assertions=violated,
            evidence={"decider_mode": mode,
                     "decision_repeats": [
                         _decision_record_to_dict(rep.decision)
                         for rep in case_result.repeats]})

    await session.commit()
    return run_public(run_row, decider_mode=mode)


async def gate_status(session: AsyncSession, *, suite_key: str,
                      tenant_id: str) -> dict:
    """threshold 行 + gate_status + 最近一次 run 的 gate_passed。三率与
    gate_passed 的 ``None`` 语义全程透传（不做任何 0/1 兜底）。"""
    latest_suite = await _get_suite_row(session, suite_key=suite_key,
                                        version=None, tenant_id=tenant_id)
    threshold_row = await session.scalar(select(EvalRegistryThreshold).where(
        EvalRegistryThreshold.tenant_id == tenant_id,
        EvalRegistryThreshold.suite_key == suite_key))
    suite_ids = select(EvalRegistrySuite.id).where(
        EvalRegistrySuite.tenant_id == tenant_id,
        EvalRegistrySuite.suite_key == suite_key)
    latest_run = await session.scalar(
        select(EvalRegistryRun)
        .where(EvalRegistryRun.tenant_id == tenant_id,
              EvalRegistryRun.suite_id.in_(suite_ids))
        .order_by(EvalRegistryRun.started_at.desc()).limit(1))
    result = threshold_public(threshold_row, suite_key)
    result["latest_suite_version"] = latest_suite.version
    result["latest_run"] = run_public(latest_run) if latest_run else None
    return result


# ---------------------------------------------------------------- 公开表示

def case_public(row: EvalRegistryCase) -> dict:
    return {
        "id": row.id, "case_key": row.case_key, "version": row.version,
        "dataset_key": row.dataset_key, "source": row.source,
        "domain": row.domain, "tags": list(row.tags or []),
        "input_snapshot": dict(row.input_snapshot or {}),
        "assertions": list(row.assertions or []),
        "scoring_fn": row.scoring_fn, "n_repeats": row.n_repeats,
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def suite_public(row: EvalRegistrySuite) -> dict:
    return {
        "id": row.id, "suite_key": row.suite_key, "version": row.version,
        "domain": row.domain, "description": row.description,
        "case_refs": list(row.case_refs or []), "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "created_by": row.created_by,
    }


def run_public(row: EvalRegistryRun, decider_mode: str = "") -> dict:
    return {
        "id": row.id, "suite_id": row.suite_id, "run_key": row.run_key,
        "trigger": row.trigger, "change_type": row.change_type,
        "candidate_id": row.candidate_id,
        "include_held_out": row.include_held_out,
        "gate_passed": row.gate_passed,          # None 语义透传
        "pass_rate": row.pass_rate,               # None = 样本不足
        "visible_pass_rate": row.visible_pass_rate,
        "held_out_pass_rate": row.held_out_pass_rate,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "completed_at": (row.completed_at.isoformat()
                         if row.completed_at else None),
        "decider_mode": decider_mode,
    }


def result_public(row: EvalRegistryResult) -> dict:
    return {
        "id": row.id, "run_id": row.run_id, "case_id": row.case_id,
        "evaluator_id": row.evaluator_id, "held_out": row.held_out,
        "passed": row.passed, "soft_score": row.soft_score,
        "compliance": row.compliance,
        "approval_correct": row.approval_correct,
        "attribution_valid": row.attribution_valid,
        "self_consistency": row.self_consistency,
        "action_efficiency": row.action_efficiency,
        "cost_tokens": row.cost_tokens, "variance": row.variance,
        "historical_agreement": row.historical_agreement,
        "violated_assertions": list(row.violated_assertions or []),
        "evidence": dict(row.evidence or {}),
    }


def threshold_public(row: EvalRegistryThreshold | None,
                     suite_key: str) -> dict:
    if row is None:
        return {"suite_key": suite_key, "configured": False,
               "gate_status": "unconfigured"}
    return {
        "suite_key": row.suite_key, "configured": True,
        "baseline_score": row.baseline_score,
        "gate_threshold": row.gate_threshold,
        "variance_ceiling": row.variance_ceiling,
        "held_out_ratio": row.held_out_ratio,
        "gate_status": row.gate_status,
        "frozen_reason": row.frozen_reason,
        "frozen_at": row.frozen_at.isoformat() if row.frozen_at else None,
        "approved_by": row.approved_by,
        "approved_at": (row.approved_at.isoformat()
                       if row.approved_at else None),
    }
