"""真实变体生成模型调用适配器（TASK 3C1-1，接线
``agent.engine.rsi.variant_generation.VariantModelCaller``）。

与 ``judge_adapter.ModelRouterJudgeCaller``（3B1-3）同一模式的第三个
接线件（第二个是失败簇分类器）：引擎侧只声明协议，这里把它接到
``app.runtime.model_router``——

1. **调用**：包一层 ``ModelRouter.chat``，与全平台其余模型调用同一条
   选路 + 熔断 + 计费链路，不绕开 model_router 直连网关。
2. **失败翻译**：``AllProvidersFailed`` 翻译成引擎声明的
   ``VariantCallUnavailableError``（``variant_generation`` 模块要求真实
   caller 在网络/限流/超时场景抛它）——``LLMVariantGenerator`` 据此把
   该槽记显式失败并继续其余槽，不静默吞、不返回假的空 turn。
3. **成本核算**：token 用量落 ``UsageRecord``，``detail.purpose =
   "prompt_variant"``（对应 judge 的 ``purpose="judge"`` 同一手法）：
   ``kind`` 仍是 ``"tokens"`` 不改计费口径，purpose 只是多一个可查询
   维度——变体生成成本可单列监控（3C 风险表「提案洪水（LLM 生成
   廉价）」的观测面）。计量是旁路，落库失败不阻断已成功的调用。
"""
from __future__ import annotations

import logging

from agent.engine.rsi.variant_generation import (VariantCallUnavailableError,
                                               VariantModelTurn)
from agent.llm_runtime.model_router import AllProvidersFailed, ModelRouter

log = logging.getLogger("variant-caller")


class ModelRouterVariantCaller:
    """``VariantModelCaller`` 协议的真实实现。

    ``router`` 参数可注入测试替身（fake router），默认取
    ``ModelRouter.get()`` 单例——与 ``judge_adapter`` 同一接入方式，
    不新开实例化路径。
    """

    def __init__(self, model: str, *, tenant_id: str = "",
                 purpose: str = "prompt_variant",
                 router: ModelRouter | None = None) -> None:
        self.model = model
        self.tenant_id = tenant_id
        self.purpose = purpose
        self._router = router

    def _router_instance(self) -> ModelRouter:
        return self._router if self._router is not None else ModelRouter.get()

    async def __call__(self, messages: tuple[dict, ...]) -> VariantModelTurn:
        router = self._router_instance()
        try:
            result = await router.chat(
                self.model, list(messages), tools=None,
                tenant_id=self.tenant_id or None)
        except AllProvidersFailed as e:
            raise VariantCallUnavailableError(
                f"variant generation call failed for model={self.model!r} "
                f"purpose={self.purpose!r}: {e}") from e
        await _record_variant_usage(
            self.tenant_id, self.model, result, purpose=self.purpose)
        return VariantModelTurn(
            content=result.content,
            cost_usd=getattr(result, "cost_usd", 0.0) or 0.0)


async def _record_variant_usage(tenant_id: str, model: str, result, *,
                                purpose: str = "prompt_variant") -> None:
    """一次变体生成调用的 token 用量落 ``usage_records``（与
    ``judge_adapter._record_judge_usage`` 同一口径的独立实现——并行任务
    线不跨模块引用对方私有函数的既有先例）。

    ``run_id`` 留空：变体生成隶属 OptimizationJob 而非平台 Run，硬塞
    假 id 只会让按 run 归集的报表出现孤儿引用。落库失败不抛——计量是
    旁路，不能把已经成功的生成调用变成失败。
    """
    from agent.domain.models import UsageRecord
    from map_platform.db import session_for
    from map_platform.db_bindings import PLATFORM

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
        log.warning("variant usage record failed tenant=%s model=%s",
                    tenant_id, model, exc_info=True)
