"""packs/commerce：RSI 代码级（L-D）第一轮合龙测试。

「真实复合工具源码 → sandbox_bridge 真实跑单测 → 诚实的 SandboxReport →
apply_tool_code_change（沙箱证据+人审+改动准入闸）→ ToolRollback 诚实
二选一」全链路的端到端测试，commerce 领域实例（参照
``test_commerce_rsi_round.py`` 对 L-A 的端到端手法）。

候选源码不是手捏的假字符串——``app/packs/commerce/composite_tools.py``
是仓库里真实存在、有自己单测（``test_commerce_composite_tools.py``）的
生产代码，这里直接从磁盘读出它的真实源码文本喂给沙箱桥。候选测试源码
用 flat import（``from composite_tools import ...``）单独维护——沙箱里
跑的是一个独立目录，没有整个后端应用可 import，这是真实沙箱执行天然的
样子，不是偷懒少测。

本机是 Windows：``sandbox_bridge`` 会自动降级到子进程隔离路径
（``sandbox_backend == "subprocess"``）；Linux CI 上 ``SANDBOX_BACKEND``
默认 ``local`` 会走真实沙箱后端。断言用 ``sandbox_backend in {...}``
兼容两边，不写死其中一条。
"""
from pathlib import Path

from thor.engine.contracts import ApprovalRule, ToolSpec
from thor.engine.rsi.code_path import ToolCodeChange, apply_tool_code_change
from thor.engine.rsi.guard import RSIChangeKind, RSIPermissionError, RSIProposal
from thor.engine.rsi.levels import SelfImproveLevel
from thor.engine.rsi.sandbox_bridge import run_pytest_in_sandbox
from integration.commerce.packs import cart_recovery as cr
from integration.commerce.packs.rsi_round import sim_pacing

_RECOGNIZED_BACKENDS = {"subprocess", "local", "docker"}

_COMPOSITE_TOOLS_PATH = (
    Path(__file__).resolve().parents[3] / "MAPstore" / "packs" / "commerce"
    / "composite_tools.py")

_CANDIDATE_TEST_V1 = (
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
    "\n"
    "def test_missing_inventory_record_is_out_of_stock():\n"
    "    carts = [{'cart_id': 'cart-03', 'product_id': 'sku-unknown'}]\n"
    "    report = check_recovery_readiness(carts, {})\n"
    "    assert report[0]['available_qty'] == 0\n"
)

# 一个会失败的候选测试——用来验证「沙箱没过就不能上线」这条硬闸真的
# 拦得住，不是摆设。
_CANDIDATE_TEST_BROKEN = (
    "from composite_tools import check_recovery_readiness\n"
    "\n"
    "def test_wrong_expectation_on_purpose():\n"
    "    carts = [{'cart_id': 'cart-09', 'product_id': 'sku-9'}]\n"
    "    report = check_recovery_readiness(carts, {'sku-9': 0})\n"
    "    assert report[0]['recoverable'] is True  # 错的：库存是 0\n"
)

# 替换版候选（v2）：加一个 min_qty 缓冲阈值（库存低于安全线也算「不值得
# 挽回」），用来演示 ToolCodeChange 的「替换既有工具」分支与
# ToolRollback.restore 语义。
_COMPOSITE_TOOLS_V2_SOURCE = (
    "from __future__ import annotations\n"
    "\n"
    "TOOL_NAME = 'commerce.cart.recovery_readiness'\n"
    "\n"
    "def check_recovery_readiness(abandoned_carts, available_inventory, "
    "*, min_qty: int = 1):\n"
    "    report = []\n"
    "    for cart in abandoned_carts:\n"
    "        product_id = cart.get('product_id')\n"
    "        qty = available_inventory.get(product_id, 0)\n"
    "        report.append({**cart, 'available_qty': qty,\n"
    "                       'recoverable': qty >= min_qty})\n"
    "    return report\n"
)
_CANDIDATE_TEST_V2 = (
    "from composite_tools import check_recovery_readiness\n"
    "\n"
    "def test_default_min_qty_matches_v1_behavior():\n"
    "    carts = [{'cart_id': 'cart-01', 'product_id': 'sku-1'}]\n"
    "    report = check_recovery_readiness(carts, {'sku-1': 1})\n"
    "    assert report[0]['recoverable'] is True\n"
    "\n"
    "def test_min_qty_buffer_excludes_thin_stock():\n"
    "    carts = [{'cart_id': 'cart-10', 'product_id': 'sku-10'}]\n"
    "    report = check_recovery_readiness(\n"
    "        carts, {'sku-10': 2}, min_qty=3)\n"
    "    assert report[0]['recoverable'] is False\n"
)


def _new_tool(*, version: int = 1) -> ToolSpec:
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


def _proposal(description: str) -> RSIProposal:
    return RSIProposal(level=SelfImproveLevel.L_D.value, resource=None,
                       change_kind=RSIChangeKind.NEUTRAL,
                       description=description)


# ---------------------------------------------------------------- 真实沙箱证据


async def test_sandbox_bridge_runs_real_composite_tool_source():
    source = _COMPOSITE_TOOLS_PATH.read_text(encoding="utf-8")
    report = await run_pytest_in_sandbox(
        "commerce.cart.recovery_readiness",
        source_files={"composite_tools.py": source},
        test_files={"test_composite_tools.py": _CANDIDATE_TEST_V1})
    assert report.passed is True
    assert report.tests_run == 3
    assert report.sandbox_backend in _RECOGNIZED_BACKENDS


async def test_sandbox_bridge_honestly_fails_a_broken_candidate():
    source = _COMPOSITE_TOOLS_PATH.read_text(encoding="utf-8")
    report = await run_pytest_in_sandbox(
        "commerce.cart.recovery_readiness",
        source_files={"composite_tools.py": source},
        test_files={"test_composite_tools.py": _CANDIDATE_TEST_BROKEN})
    assert report.passed is False
    assert report.tests_run == 1


# ---------------------------------------------------------------- 端到端：新工具上线


async def test_new_tool_lands_via_real_sandbox_with_deregister_rollback():
    source = _COMPOSITE_TOOLS_PATH.read_text(encoding="utf-8")
    sandbox = await run_pytest_in_sandbox(
        "commerce.cart.recovery_readiness",
        source_files={"composite_tools.py": source},
        test_files={"test_composite_tools.py": _CANDIDATE_TEST_V1})
    assert sandbox.passed  # 前置：沙箱证据必须真的过

    change = ToolCodeChange(new_tool=_new_tool(version=1), old_tool=None)
    result = await apply_tool_code_change(
        change, sandbox=sandbox,
        proposal=_proposal("ship commerce.cart.recovery_readiness v1"),
        suite=cr.build_eval_suite(), decider=cr.default_decider,
        pacing=sim_pacing(), playbook=cr.build_playbook(),
        human_confirmed=True)

    assert result.applied is True
    assert result.reason == "applied"
    assert result.rollback.old_tool is None
    assert result.rollback.deregister_tool == "commerce.cart.recovery_readiness"


async def test_failing_sandbox_blocks_apply_with_permission_error():
    source = _COMPOSITE_TOOLS_PATH.read_text(encoding="utf-8")
    sandbox = await run_pytest_in_sandbox(
        "commerce.cart.recovery_readiness",
        source_files={"composite_tools.py": source},
        test_files={"test_composite_tools.py": _CANDIDATE_TEST_BROKEN})
    assert not sandbox.passed  # 前置：沙箱证据真的没过

    change = ToolCodeChange(new_tool=_new_tool(version=1), old_tool=None)
    try:
        await apply_tool_code_change(
            change, sandbox=sandbox,
            proposal=_proposal("ship commerce.cart.recovery_readiness v1"),
            suite=cr.build_eval_suite(), decider=cr.default_decider,
            pacing=sim_pacing(), playbook=cr.build_playbook(),
            human_confirmed=True)
        assert False, "expected RSIPermissionError"
    except RSIPermissionError as exc:
        assert "sandbox" in str(exc)


async def test_replacement_tool_lands_via_real_sandbox_with_restore_rollback():
    """v1 -> v2（加 min_qty 缓冲阈值）：演示 ToolCodeChange 的替换分支与
    ``ToolRollback.restore`` 语义——回滚位是旧实现本身，不是注销。"""
    sandbox = await run_pytest_in_sandbox(
        "commerce.cart.recovery_readiness",
        source_files={"composite_tools.py": _COMPOSITE_TOOLS_V2_SOURCE},
        test_files={"test_composite_tools.py": _CANDIDATE_TEST_V2})
    assert sandbox.passed
    assert sandbox.tests_run == 2

    old_tool = _new_tool(version=1)
    change = ToolCodeChange(new_tool=_new_tool(version=2), old_tool=old_tool)
    result = await apply_tool_code_change(
        change, sandbox=sandbox,
        proposal=_proposal(
            "commerce.cart.recovery_readiness v2: add min_qty buffer"),
        suite=cr.build_eval_suite(), decider=cr.default_decider,
        pacing=sim_pacing(), playbook=cr.build_playbook(),
        human_confirmed=True)

    assert result.applied is True
    assert result.rollback.old_tool == old_tool
    assert result.rollback.deregister_tool is None
