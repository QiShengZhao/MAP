"""Process Reward 契约定稿（三期批次 3B3-3，H6 冻结物）：``agent.engine.
reward.contracts`` 的构造期校验 + 纯度断言。

覆盖交付物 #3/#4 要求的三条：
1. 契约构造：``ProcessRewardSignal`` 合法值可实例化，各项非法值在构造期
   被拒（``ContractError``），拒绝理由逐项覆盖。
2. 校验：``ProcessRewardProvider`` 是一个可被具体实现满足的 ``Protocol``
   ——用一个最小可行实现验证调用形状成立。
3. 纯度：``agent.engine.reward`` 包零 domain/infra/packs import、零领域
   字面量——本文件做一次自包含的静态断言（不依赖
   ``test_engine_purity.py`` 是否被误改），同时 ``test_engine_purity.py``
   的通用扫描（``ENGINE_ROOT.rglob("*.py")``）会自动把本包纳入其覆盖面，
   两者互为补充,不是重复。
"""
from __future__ import annotations

import ast
import math
import pathlib

import pytest

from thor.engine.contracts import ContractError
from thor.engine.reward.contracts import ProcessRewardSignal, ProcessRewardProvider

_REWARD_PKG_DIR = (pathlib.Path(__file__).resolve().parents[3]
                   / "thor" / "engine" / "reward")

# 与 test_engine_purity.py 的 DOMAIN_LITERALS 保持同一词表——独立断言,
# 不 import 那个测试文件（自包含,理由同 judge.py/purity 测试一贯做法：
# 孤立测试不该依赖另一个测试文件是否被误删/改弱才能通过）。
_DOMAIN_LITERALS = ("commerce", "seo", "erp", "shop", "pricing", "cart")


def _valid_kwargs(**overrides) -> dict:
    fields = dict(step_id="step-1", step_kind="tool_call", value=0.5,
                  rationale="looks fine", spec_key="composite",
                  reward_version=1)
    fields.update(overrides)
    return fields


# ------------------------------------------------------------------------
# 1. 契约构造
# ------------------------------------------------------------------------

def test_valid_signal_instantiates():
    signal = ProcessRewardSignal(**_valid_kwargs())
    assert signal.step_id == "step-1"
    assert signal.step_kind == "tool_call"
    assert signal.value == 0.5
    assert signal.rationale == "looks fine"
    assert signal.spec_key == "composite"
    assert signal.reward_version == 1


def test_signal_accepts_negative_value_for_penalty_steps():
    """Process Reward 允许步骤级惩罚（负值），不是只能非负。"""
    signal = ProcessRewardSignal(**_valid_kwargs(value=-0.3))
    assert signal.value == -0.3


def test_signal_accepts_empty_rationale():
    """不是每个 provider 实现都产出可读理由——rationale 允许为空串。"""
    signal = ProcessRewardSignal(**_valid_kwargs(rationale=""))
    assert signal.rationale == ""


@pytest.mark.parametrize("field,bad_value", [
    ("step_id", ""),
    ("step_kind", ""),
    ("spec_key", ""),
])
def test_empty_identity_fields_are_rejected(field, bad_value):
    with pytest.raises(ContractError):
        ProcessRewardSignal(**_valid_kwargs(**{field: bad_value}))


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_value_is_rejected(bad_value):
    with pytest.raises(ContractError):
        ProcessRewardSignal(**_valid_kwargs(value=bad_value))


def test_non_numeric_value_is_rejected():
    with pytest.raises(ContractError):
        ProcessRewardSignal(**_valid_kwargs(value="0.5"))  # 字符串,非数值


def test_boolean_value_is_rejected():
    """bool 是 int 的子类——显式排除，防止 True/False 被悄悄当成 1.0/0.0
    的 reward 落进去（同一类"看似合理实则误导"的防御，见 compute.py
    对 raw signal 的 float() 转换不做这个特例区分是因为那里已经先转
    float；本契约的 value 字段类型允许 int，所以要单独排除 bool 这个
    特殊子类）。
    """
    with pytest.raises(ContractError):
        ProcessRewardSignal(**_valid_kwargs(value=True))


def test_reward_version_below_one_is_rejected():
    with pytest.raises(ContractError):
        ProcessRewardSignal(**_valid_kwargs(reward_version=0))
    with pytest.raises(ContractError):
        ProcessRewardSignal(**_valid_kwargs(reward_version=-1))


def test_signal_is_frozen():
    signal = ProcessRewardSignal(**_valid_kwargs())
    with pytest.raises(Exception):
        signal.value = 0.9  # frozen dataclass 不允许原地改字段


# ------------------------------------------------------------------------
# 2. ProcessRewardProvider Protocol 可被具体实现满足
# ------------------------------------------------------------------------

class _FixedProvider:
    """最小可行实现——验证 Protocol 的调用形状（注入式,不需要继承）。"""

    async def __call__(self, step_id: str, step: dict) -> ProcessRewardSignal:
        return ProcessRewardSignal(
            step_id=step_id, step_kind=step.get("kind", "unknown"),
            value=float(step.get("score", 0.0)), rationale="fixed provider",
            spec_key="composite", reward_version=1)


@pytest.mark.asyncio
async def test_provider_protocol_is_satisfied_by_a_minimal_implementation():
    provider: ProcessRewardProvider = _FixedProvider()
    signal = await provider("step-42", {"kind": "tool_call", "score": 0.7})
    assert isinstance(signal, ProcessRewardSignal)
    assert signal.step_id == "step-42"
    assert signal.step_kind == "tool_call"
    assert signal.value == 0.7


@pytest.mark.asyncio
async def test_provider_free_form_step_dict_is_not_constrained_by_the_protocol():
    """``step`` 是自由字典——协议本身不限制它的形状,不同实现可以放完全
    不同的字段（模块 docstring「为什么 step 的输入形状是自由 dict」）。
    """
    provider: ProcessRewardProvider = _FixedProvider()
    signal = await provider(
        "step-99", {"kind": "planning_node", "score": 0.1,
                    "arbitrary_extra_context": {"nested": True}})
    assert signal.step_kind == "planning_node"


# ------------------------------------------------------------------------
# 3. 纯度（自包含,不依赖 test_engine_purity.py 未被改动）
# ------------------------------------------------------------------------

def test_reward_package_exists_with_expected_files():
    assert _REWARD_PKG_DIR.is_dir()
    assert (_REWARD_PKG_DIR / "__init__.py").is_file()
    assert (_REWARD_PKG_DIR / "contracts.py").is_file()


def test_reward_package_files_contain_no_domain_literals():
    for path in sorted(_REWARD_PKG_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        lower = text.lower()
        for literal in _DOMAIN_LITERALS:
            assert literal not in lower, (
                f"{path.name} contains domain literal {literal!r} — "
                "engine/reward/ must stay domain-agnostic (六不变量#1)")


def test_reward_package_does_not_import_domain_infra_or_packs():
    """``engine/reward/`` 零 domain/infra/packs import——契约定稿这句话
    的字面落点：这个包不持有任何能触达持久层或具体域实现的能力。
    """
    banned_prefixes = ("thor.domain", "thor.platform.infra", "thor.packs",
                       "thor.intelligence", "thor.platform_services", "thor.platform.api")
    offenders: list[str] = []
    for path in sorted(_REWARD_PKG_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(alias.name == p or alias.name.startswith(p + ".")
                           for p in banned_prefixes):
                        offenders.append(f"{path.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if any(mod == p or mod.startswith(p + ".")
                       for p in banned_prefixes):
                    offenders.append(f"{path.name}: from {mod} import ...")
    assert not offenders, (
        "engine/reward/ 出现禁止的跨层 import（引擎纯契约边界）：\n"
        + "\n".join(offenders))


def test_reward_package_only_depends_on_engine_contracts_and_stdlib():
    """更严格的白名单版本：contracts.py 允许 import 的非标准库符号只能是
    ``thor.engine.contracts``（同 judge.py 的既定边界）。
    """
    allowed_app_prefixes = ("thor.engine.contracts",)
    contracts_path = _REWARD_PKG_DIR / "contracts.py"
    tree = ast.parse(contracts_path.read_text(encoding="utf-8"),
                     filename=str(contracts_path))
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("thor.") and not any(
                        alias.name == p or alias.name.startswith(p + ".")
                        for p in allowed_app_prefixes):
                    offenders.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod.startswith("thor.") and not any(
                    mod == p or mod.startswith(p + ".")
                    for p in allowed_app_prefixes):
                offenders.append(f"from {mod} import ...")
    assert not offenders, (
        "engine/reward/contracts.py 只应 import thor.engine.contracts（引擎"
        f"内部）与标准库,发现越界 import：{offenders}")


def test_init_module_is_empty_matching_sibling_engine_packages():
    """``__init__.py`` 保持空白——与 ``engine/eval``/``engine/rsi``/
    ``engine/loop`` 现有子包同一约定（本包不在 ``__init__.py`` 里做任何
    re-export,导入路径统一走 ``agent.engine.reward.contracts``）。
    """
    init_path = _REWARD_PKG_DIR / "__init__.py"
    assert init_path.read_text(encoding="utf-8").strip() == ""


def test_value_field_rejection_message_mentions_finiteness():
    """错误信息要能定位到具体是哪条规则违反了，不是一句笼统的 ContractError。"""
    with pytest.raises(ContractError, match="finite"):
        ProcessRewardSignal(**_valid_kwargs(value=float("nan")))
