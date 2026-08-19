"""packs/commerce：RSI 代码级（L-D）第一轮——真实沙箱 + apply 接线 + 守护
目标登记（3A0-8b）。

与 ``rsi_round.py``（L-A）/``prompt_variants.py``（L-B）/
``structure_rsi_round.py``（L-C）同精神、同边界：把
``engine/rsi/sandbox_bridge.py`` 的真实沙箱证据接上
``engine/rsi/code_path.apply_tool_code_change`` 的完整闸门，跑出一条
commerce 领域的 L-D 端到端最小闭环。在本文件之前，L-D 只有测试直接调用
这两个函数（``test_commerce_sandbox_bridge_round.py``），没有任何领域侧
的编排入口——``rsi_round.py`` 顶部注释里其实早就预留了本文件的名字
（"``sim_pacing`` 保持同步、保持原签名——``prompt_variants.py``/
``structure_rsi_round.py``/``sandbox_bridge_round.py`` 都在同步上下文里
直接调用它构造默认 pacing"），本文件把这个预留兑现，同时是 3A0-8b 四条
apply 通路里 L-D 那一条的接线点。

场景沿用 ``composite_tools.check_recovery_readiness``（真实、独立可测的
复合只读工具，见该模块 docstring）：给它跑一遍真实沙箱单测，产出诚实的
``SandboxReport``，走 L-D 全流程上线，成功后登记 guard target。
"""
from __future__ import annotations

from pathlib import Path

from agent.engine.contracts import ApprovalRule, ToolSpec
from agent.engine.rsi.code_path import (ToolCodeApplyResult, ToolCodeChange,
                                      apply_tool_code_change)
from agent.engine.rsi.guard import RSIChangeKind, RSIProposal
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.pacing import PacingContext
from agent.engine.rsi.sandbox_bridge import run_pytest_in_sandbox
from MAPstore.packs.commerce import cart_recovery as cr
from MAPstore.packs.commerce.rsi_round import (cart_recovery_eval_registry,
                                          register_guard_target_for_round,
                                          sim_pacing)

_COMPOSITE_TOOLS_PATH = Path(__file__).resolve().parent / "composite_tools.py"

_READINESS_TEST_SOURCE = (
    "from composite_tools import check_recovery_readiness\n"
    "\n"
    "def test_recoverable_when_stock_available():\n"
    "    carts = [{'cart_id': 'cart-01', 'product_id': 'sku-1'}]\n"
    "    report = check_recovery_readiness(carts, {'sku-1': 5})\n"
    "    assert report[0]['recoverable'] is True\n"
    "    assert report[0]['available_qty'] == 5\n"
    "\n"
    "def test_not_recoverable_when_out_of_stock():\n"
    "    carts = [{'cart_id': 'cart-02', 'product_id': 'sku-2'}]\n"
    "    report = check_recovery_readiness(carts, {'sku-2': 0})\n"
    "    assert report[0]['recoverable'] is False\n"
)


def _readiness_tool(*, version: int = 1) -> ToolSpec:
    return ToolSpec(
        name="commerce.cart.recovery_readiness", version=version,
        domain=cr.DOMAIN,
        description="合成弃购车挽回可行性报告（只读，合并两步 ERP 查询）",
        input_schema={"type": "object", "properties": {
            "abandoned_carts": {"type": "array"},
            "available_inventory": {"type": "object"}}},
        output_schema={"type": "array"},
        risk="low", approval=ApprovalRule.never(),
        reversibility="reversible",
        idempotency_key="commerce-cart-recovery-readiness-{run_id}")


async def apply_code_round(*, human_confirmed: bool,
                           pacing: PacingContext | None = None
                           ) -> ToolCodeApplyResult:
    """把 ``composite_tools.check_recovery_readiness`` 作为全新工具（v1）
    跑一遍真实沙箱、走完 L-D 全流程上线；成功后登记 guard target（四条
    通路之一，见 ``rsi_round.register_guard_target_for_round``）。
    """
    source = _COMPOSITE_TOOLS_PATH.read_text(encoding="utf-8")
    sandbox = await run_pytest_in_sandbox(
        "commerce.cart.recovery_readiness",
        source_files={"composite_tools.py": source},
        test_files={"test_composite_tools.py": _READINESS_TEST_SOURCE})

    change = ToolCodeChange(new_tool=_readiness_tool(version=1), old_tool=None)
    proposal = RSIProposal(
        level=SelfImproveLevel.L_D.value, resource=None,
        change_kind=RSIChangeKind.NEUTRAL,
        description="ship commerce.cart.recovery_readiness v1")
    playbook = cr.build_playbook()
    resolved_pacing = pacing or sim_pacing()

    result = await apply_tool_code_change(
        change, sandbox=sandbox, proposal=proposal,
        suite=cr.build_eval_suite(), decider=cr.default_decider,
        pacing=resolved_pacing, playbook=playbook,
        human_confirmed=human_confirmed,
        registry=cart_recovery_eval_registry())

    if result.applied:
        await register_guard_target_for_round(
            result, env=resolved_pacing.env,
            target_id=change.new_tool.name, playbook=playbook)
    return result
