"""真实 Judge 模型调用适配器（TASK 3B1-3，runtime/ 归 E 线）。

``agent.engine.eval.judge.JudgeModelCaller`` 是引擎侧留给"真实模型调用"的
注入点——协议本身刻意不知道调哪个 provider、走哪条网关、算不算成本，
这些细节全部活在引擎外（见 ``judge.py`` 模块 docstring）。本模块把这个
协议接到 ``app.runtime.model_router``：

1. **调用**：包一层 ``ModelRouter.chat``，与全平台其余 agent（
   ``execution/runner.py`` 等）走同一条选路 + 熔断 + 计费链路——不绕开
   model_router 直连网关（与 ``MAPstore/services/shop_erp/erp_ai.py`` 模块 docstring
   点名的止血纪律同一条红线）。
2. **失败翻译**：``model_router.chat`` 把网络 / 超时 / 限流等失败统一
   聚合成 ``AllProvidersFailed``（见 ``model_router.py`` 的
   ``except Exception`` 循环——单个 provider 的超时/网络/限流错误都被
   捕获、记录、failover 到下一个 provider，全部候选耗尽才对外抛出）。
   本模块把它翻译成 ``JudgeCallError``——调用方（``LLMJudge.score``/
   ``PairwiseJudge.judge``）据此可以把"Judge 本身打不通"与
   ``agent.engine.eval.judge.JudgeResponseError``（Judge 回复格式不对，
   模型答上了但答歪了）区分开，这是两类需要不同处理的失败，**不静默吞**
   ——不返回一个内容为空的假 ``JudgeModelTurn`` 掩盖调用失败，那样会让
   下游把"Judge 没跑起来"误判成"Judge 判了空/低分"。
3. **成本核算**：token 用量落库复用 ``MAPstore/services/shop_erp/erp_ai.
   _record_token_usage`` 确立的先例——同一 ``UsageRecord`` 通路（
   ``/v1/usage/summary`` 与 ``billing_reporter`` 都读它）、同一纪律（自开
   PLATFORM 会话、独立事务、计量失败不阻断已经成功的调用）。唯一差异是
   ``detail.purpose = "judge"`` 标记（对应 ``detail.source = "erp_ai"``
   的同一手法）：``kind`` 仍是 ``"tokens"``，不改变既有计费口径，
   ``purpose`` 只是多一个可查询维度，供 batch3B-plan.md §5 风险表点名的
   「judge 成本单列监控」使用。
"""
from __future__ import annotations

import json
import logging

from thor_platform.config import settings
from thor.engine.eval.judge import JudgeModelTurn
from thor.llm_runtime.model_router import AllProvidersFailed, ModelRouter

log = logging.getLogger("judge-adapter")


class JudgeCallError(Exception):
    """Judge 模型调用失败（网络 / 超时 / 限流 / 无可用 provider），经
    ``model_router`` 翻译后的可识别失败。与
    ``agent.engine.eval.judge.JudgeResponseError``（响应解析失败——模型
    答上了、格式不对）是两类不同问题：前者是"没打通"，后者是"打通了但
    答歪了"，调用方需要能分开处理（比如前者更适合重试/告警，后者可能
    需要人工核对 rubric）。
    """


class ModelRouterJudgeCaller:
    """``agent.engine.eval.judge.JudgeModelCaller`` 协议的真实实现。

    ``router`` 参数可注入测试替身（fake router），默认取
    ``ModelRouter.get()`` 单例——与全仓其余调用 model_router 的代码同一
    接入方式，不新开一条实例化路径。
    """

    def __init__(self, model: str, *, tenant_id: str = "",
                purpose: str = "judge",
                router: ModelRouter | None = None) -> None:
        self.model = model
        self.tenant_id = tenant_id
        self.purpose = purpose
        self._router = router

    def _router_instance(self) -> ModelRouter:
        return self._router if self._router is not None else ModelRouter.get()

    async def __call__(self, messages: tuple[dict, ...]) -> JudgeModelTurn:
        router = self._router_instance()
        try:
            result = await router.chat(
                self.model, list(messages), tools=None,
                tenant_id=self.tenant_id or None)
        except AllProvidersFailed as e:
            raise JudgeCallError(
                f"judge model call failed for model={self.model!r} "
                f"purpose={self.purpose!r}: {e}") from e
        await _record_judge_usage(
            self.tenant_id, self.model, result, purpose=self.purpose)
        return JudgeModelTurn(
            content=result.content,
            cost_usd=getattr(result, "cost_usd", 0.0) or 0.0)


async def _record_judge_usage(tenant_id: str, model: str, result, *,
                              purpose: str = "judge") -> None:
    """把一次 Judge 模型调用的 token 用量落 ``usage_records``（与
    ``erp_ai._record_token_usage`` 同一口径,见模块 docstring 第 3 点）。

    ``run_id`` 留空——Judge 调用不隶属任何平台 Run（可能是 Eval Registry
    的一次异步打分,也可能压根没有 run 上下文),与 ``erp_ai`` 同款理由:
    硬塞一个假 id 只会让按 run 归集的报表出现查不到的孤儿引用。

    不落库失败不抛:计量是旁路,不能把已经成功的 Judge 调用变成失败
    ——``JudgeCallError`` 只应该在模型调用本身失败时抛出。
    """
    from thor.domain.models import UsageRecord
    from thor_platform.db import session_for
    from thor_platform.db_bindings import PLATFORM

    usage = getattr(result, "usage", None) or {}
    prompt = int(usage.get("prompt") or 0)
    completion = int(usage.get("completion") or 0)
    total = prompt + completion
    if total <= 0:
        return
    try:
        async with session_for(PLATFORM) as pdb:
            pdb.add(UsageRecord(
                tenant_id=tenant_id or "", workspace_id="", run_id="",
                kind="tokens",
                detail={"prompt": prompt, "completion": completion,
                        "by_model": {model: total},
                        "cost_usd": round(
                            getattr(result, "cost_usd", 0.0) or 0.0, 6),
                        "purpose": purpose},
                quantity=total))
            await pdb.commit()
    except Exception:  # noqa: BLE001 —— 计量失败不阻断业务
        log.warning("judge usage record failed tenant=%s model=%s",
                    tenant_id, model, exc_info=True)


# ------------------------------------------------------- 白名单灰度接线

def parse_allowed_suites(raw: str) -> frozenset[str]:
    """解析 ``EVAL_LLM_JUDGE_SUITES`` 配置文本（JSON 数组字符串）为
    suite_id 集合。

    格式错误（非 JSON / 不是数组）视为空白名单，不抛异常——配置写错的
    后果应该是"Judge 不生效"（安全默认,与下面 ``judge_enabled_for_suite``
    的"空=不调用"策略一致方向）,而不是让读配置这一步本身炸掉调用方。
    """
    if not raw:
        return frozenset()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        log.warning(
            "EVAL_LLM_JUDGE_SUITES is not valid JSON, treating as empty: %r",
            raw)
        return frozenset()
    if not isinstance(parsed, list):
        log.warning(
            "EVAL_LLM_JUDGE_SUITES must be a JSON array, treating as "
            "empty: %r", raw)
        return frozenset()
    return frozenset(str(s) for s in parsed)


def resolve_allowed_suites(raw_config: str | None = None) -> frozenset[str]:
    """从配置解析出当前生效的 Judge suite 白名单——供调用方组装
    ``LLMJudge``/``PairwiseJudge`` 的 ``allowed_suites`` 构造参数。

    直接透传解析结果,空集合原样传给 Judge 构造函数:engine 侧
    ``_permits_suite`` 对"空 frozenset"的解释是"未配置白名单,不限制"
    ——这是引擎侧的机制语义,本函数不改它,也不在这里替换成别的值掩盖它
    （"默认配置下不调 Judge"这条策略语义由 ``judge_enabled_for_suite``
    在更早的一步——决定"要不要构造 Judge"——把关,见该函数文档)。
    """
    raw = settings.EVAL_LLM_JUDGE_SUITES if raw_config is None else raw_config
    return parse_allowed_suites(raw)


def judge_enabled_for_suite(suite_id: str, *,
                            raw_config: str | None = None) -> bool:
    """服务层策略判断:这个 suite 现在允不允许触发 Judge 打分。

    ``EVAL_LLM_JUDGE_SUITES`` 解析后为空列表 → 不调 Judge(prod 默认关,
    与全仓其它旗标如 ``ERP_AI_ENABLED``"默认关闭,显式开启才生效"的惯例
    一致)。这条"空=不调用"的策略语义**只在这一层**——服务层/orchestrator
    在决定"要不要为这个 suite 构造并调用 Judge"之前必须先查这个函数,
    不放行就压根不构造 Judge、不触达引擎侧那层判定;engine 侧
    ``LLMJudge``/``PairwiseJudge`` 的 ``allowed_suites`` 参数本身"空
    frozenset=不限制"的机制语义因此不需要改、也不会被改到——那是另一层
    (已构造好的 Judge 内部,对已经决定要调用的场景做二次校验)的语义,
    两层判断的默认方向刻意不同(策略层默认关、机制层默认不限制),互不
    覆盖对方。

    白名单命中(非空且 suite_id 在其中)才返回 True。
    """
    allowed = resolve_allowed_suites(raw_config)
    if not allowed:
        return False
    return suite_id in allowed
