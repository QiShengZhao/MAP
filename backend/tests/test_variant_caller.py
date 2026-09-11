"""``app.runtime.variant_caller``（TASK 3C1-1 接线件）。

镜像 ``test_judge_adapter.py`` 的四条纪律，落到变体生成侧：
1. ``AllProvidersFailed`` 翻译为引擎声明的 ``VariantCallUnavailableError``
   （``LLMVariantGenerator`` 据此把该槽记显式失败），不静默吞。
2. 成功调用原样透传 content/cost，不包装不裁剪。
3. token 用量落 ``UsageRecord``，``detail.purpose == "prompt_variant"``
   可查询单列（提案洪水风险的成本观测面）。
4. 计量是旁路：落库失败不把已成功的生成调用变成失败。
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.models import UsageRecord
from thor.engine.rsi.variant_generation import VariantCallUnavailableError
from thor_platform import db as db_mod
from thor.llm_runtime.model_router import AllProvidersFailed
from thor.llm_runtime.variant_caller import ModelRouterVariantCaller

pytestmark = pytest.mark.asyncio

TENANT = "tenant-variant-caller"


class _FakeRouter:
    def __init__(self, *, raises=None, result=None):
        self.raises = raises
        self.result = result
        self.calls = []

    async def chat(self, model, messages, tools=None, tenant_id=None, **_kw):
        self.calls.append({"model": model, "messages": messages,
                           "tenant_id": tenant_id})
        if self.raises is not None:
            raise self.raises
        return self.result


def _result(content='{"text": "a fresh variant"}',
            prompt=100, completion=20, cost=0.0005):
    return SimpleNamespace(content=content,
                           usage={"prompt": prompt, "completion": completion},
                           cost_usd=cost)


async def test_all_providers_failed_translates_to_unavailable():
    router = _FakeRouter(raises=AllProvidersFailed(
        "newapi-default: TimeoutError: timed out"))
    caller = ModelRouterVariantCaller("gen-model", router=router)

    with pytest.raises(VariantCallUnavailableError) as exc_info:
        await caller(({"role": "user", "content": "rewrite"},))

    assert "TimeoutError" in str(exc_info.value)
    assert "gen-model" in str(exc_info.value)


async def test_successful_call_passes_content_and_cost_through():
    router = _FakeRouter(result=_result())
    caller = ModelRouterVariantCaller("gen-model", tenant_id=TENANT,
                                      router=router)
    turn = await caller(({"role": "user", "content": "rewrite"},))
    assert turn.content == _result().content
    assert turn.cost_usd == pytest.approx(0.0005)
    assert router.calls[0]["model"] == "gen-model"
    assert router.calls[0]["tenant_id"] == TENANT


@pytest.fixture
async def platform_db(db_engine, monkeypatch):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    async with factory() as s:
        yield s


async def test_variant_usage_is_tagged_with_purpose(platform_db):
    router = _FakeRouter(result=_result(prompt=900, completion=180))
    caller = ModelRouterVariantCaller("gen-model", tenant_id=TENANT,
                                      router=router)

    await caller(({"role": "user", "content": "rewrite"},))

    row = await platform_db.scalar(select(UsageRecord).where(
        UsageRecord.tenant_id == TENANT))
    assert row is not None, "变体生成用量没落库 → 提案洪水成本不可观测"
    assert row.kind == "tokens"
    assert row.quantity == 1080
    assert row.detail["purpose"] == "prompt_variant"
    assert row.detail["by_model"] == {"gen-model": 1080}


async def test_usage_recording_never_breaks_a_successful_call(monkeypatch):
    def _boom(*_a, **_kw):
        raise RuntimeError("db gone")

    monkeypatch.setattr(db_mod, "session_maker", _boom)
    router = _FakeRouter(result=_result())
    caller = ModelRouterVariantCaller("gen-model", tenant_id=TENANT,
                                      router=router)

    turn = await caller(({"role": "user", "content": "rewrite"},))
    assert turn.content  # 不抛即通过
