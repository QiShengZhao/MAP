"""engine/harness/context.py：Context Assembly。"""
from agent.engine.harness.context import (ContextBudget, ContextMaterial,
                                        DefaultContextStrategy, MemoryItem,
                                        estimate_tokens)

STRATEGY = DefaultContextStrategy()


def test_system_prompt_and_objective_and_signals_always_included():
    material = ContextMaterial(
        system_prompt="You are a pricing agent.",
        objective={"min_margin": 0.2},
        signals={"commerce.gross_margin": 0.18})
    result = STRATEGY.assemble(material, ContextBudget(max_tokens=10_000))
    system_msg = result.messages[0]["content"]
    assert "pricing agent" in system_msg
    assert "min_margin" in system_msg
    assert "commerce.gross_margin" in system_msg


def test_memory_included_when_budget_allows():
    items = tuple(MemoryItem(id=f"m{i}", content=f"note {i}" * 5)
                  for i in range(3))
    material = ContextMaterial(system_prompt="sys", memory_items=items)
    result = STRATEGY.assemble(material, ContextBudget(max_tokens=10_000))
    assert set(result.included_memory_ids) == {"m0", "m1", "m2"}
    assert result.dropped_memory_ids == ()
    assert result.truncated is False


def test_memory_dropped_when_budget_tight_lowest_priority_first():
    low = MemoryItem(id="low", content="x" * 400, confidence=0.1)
    high = MemoryItem(id="high", content="x" * 400, confidence=0.9)
    pinned = MemoryItem(id="pinned", content="x" * 400, confidence=0.1,
                        pinned=True)
    material = ContextMaterial(system_prompt="s", memory_items=(low, high,
                                                                pinned))
    # 预算只够容纳 system + 1 条记忆
    budget = ContextBudget(max_tokens=estimate_tokens("s") + 105)
    result = STRATEGY.assemble(material, budget)
    # pinned 优先于置信度更高的 high
    assert "pinned" in result.included_memory_ids
    assert "low" in result.dropped_memory_ids
    assert result.truncated is True


def test_tool_schemas_never_dropped_even_under_tight_budget():
    schema = {"type": "function", "function": {"name": "commerce.pricing.set",
                                               "parameters": {}}}
    material = ContextMaterial(system_prompt="s", tool_schemas=(schema,))
    # 预算故意设得比 system+schema 还小
    result = STRATEGY.assemble(material, ContextBudget(max_tokens=1))
    # 组装仍然成功产出（不因预算不足而报错/丢工具），只是会超出预算记账
    assert result.messages[0]["role"] == "system"
    assert result.token_estimate >= estimate_tokens("s")


def test_user_message_appended_as_separate_turn():
    material = ContextMaterial(system_prompt="s", user_message="what now?")
    result = STRATEGY.assemble(material, ContextBudget(max_tokens=10_000))
    assert len(result.messages) == 2
    assert result.messages[1] == {"role": "user", "content": "what now?"}


def test_estimate_tokens_matches_model_router_heuristic():
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("") == 0
