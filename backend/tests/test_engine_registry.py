"""统一工具注册表的注册期校验测试。

注册表能做的、单个 ToolSpec 做不到的，是**跨引用校验**：preview 工具是不是
真的只读、补偿工具存不存在、effect_signals 指向的信号有没有声明。
这几条漏掉都不会立刻报错，只会让审批闸门与归因悄悄失效。
"""
import pytest

from agent.engine.contracts import (
    ApprovalRule, CandidateAction, Compensation, ContractError, DomainPack,
    ExpectedEffect, Playbook, SignalSpec, ToolSpec, Trigger,
)
from agent.engine.registry import (
    PolicyView, RegistryError, ToolRegistry, render_idempotency_key,
)

D = "widgets"


def _tool(name="pricing.set", **over):
    base = dict(
        name=f"{D}.{name}", version=1, domain=D, description="x",
        input_schema={"type": "object"}, output_schema={}, risk="high",
        approval=ApprovalRule.never(), reversibility="reversible",
        idempotency_key="{run_id}:{item_id}",
    )
    base.update(over)
    return ToolSpec(**base)


def _readonly(name="pricing.preview"):
    return _tool(name=name, risk="low", reversibility="reversible",
                 idempotency_key="{run_id}")


def _signal(name="margin", **over):
    base = dict(name=f"{D}.{name}", domain=D, entity="item", bucket="1d",
                unit="ratio", agg="avg", origin="internal", source="metrics")
    base.update(over)
    return SignalSpec(**base)


async def _noop(**_):
    return {}


class _Policy:
    def __init__(self, allowed=(), forced=()):
        self.allowed_tools = list(allowed)
        self.approval_required_tools = list(forced)


# ------------------------------------------------------------------ 基本注册

def test_register_and_get_latest_version():
    r = ToolRegistry()
    r.register(_tool(), _noop)
    r.register(_tool(version=2), _noop)
    assert r.get(f"{D}.pricing.set").spec.version == 2
    assert r.get(f"{D}.pricing.set", version=1).spec.version == 1


def test_same_name_and_version_cannot_be_registered_twice():
    r = ToolRegistry()
    r.register(_tool(), _noop)
    with pytest.raises(RegistryError, match="already registered"):
        r.register(_tool(), _noop)


def test_unknown_tool_lookup_raises():
    r = ToolRegistry()
    with pytest.raises(RegistryError, match="unknown tool"):
        r.get(f"{D}.ghost.act")


def test_old_versions_stay_available_for_replay():
    """历史轨迹要靠版本号解释「当时这个工具是什么语义」，旧版不能被顶掉。"""
    r = ToolRegistry()
    r.register(_tool(description="v1 semantics"), _noop)
    r.register(_tool(version=2, description="v2 semantics"), _noop)
    assert r.get(f"{D}.pricing.set", 1).spec.description == "v1 semantics"


# ------------------------------------------------------------------ seal

def test_seal_rejects_tool_without_handler():
    r = ToolRegistry()
    r.register(_tool())                       # 只声明契约，没接执行体
    with pytest.raises(RegistryError, match="no handler bound"):
        r.seal()


def test_sealed_registry_refuses_further_registration():
    """运行期动态塞工具是审计噩梦——封口后一律拒绝。"""
    r = ToolRegistry()
    r.register(_tool(), _noop)
    r.seal()
    with pytest.raises(RegistryError, match="sealed"):
        r.register(_tool(name="other.act"), _noop)


def test_seal_is_guarded_not_silent():
    r = ToolRegistry()
    r.register(_tool(), _noop)
    r.seal()
    with pytest.raises(RegistryError, match="sealed"):
        r.seal()


# ------------------------------------------------------------------ preview 只读

def test_preview_of_irreversible_tool_must_be_read_only():
    """一个自身会改状态的 preview，等于让人在「预览」时就把事做了。

    这会把不可逆动作的审批闸门彻底架空，且没有任何报错。
    """
    r = ToolRegistry()
    mutating_preview = _tool(name="content.preview", risk="high",
                             reversibility="reversible")
    r.register(mutating_preview, _noop)
    r.register(_tool(name="content.purge", reversibility="irreversible",
                     approval=ApprovalRule.mandatory(),
                     preview=f"{D}.content.preview"), _noop)
    with pytest.raises(RegistryError, match="must be read-only"):
        r.seal()


def test_preview_with_effect_signals_is_rejected():
    """声明了 effect_signals 就说明它会改变世界，不配当 preview。"""
    r = ToolRegistry()
    r.register_signal(_signal())
    peeker = _tool(name="content.preview", risk="low",
                   reversibility="reversible",
                   effect_signals=(f"{D}.margin",))
    r.register(peeker, _noop)
    r.register(_tool(name="content.purge", reversibility="irreversible",
                     approval=ApprovalRule.mandatory(),
                     preview=f"{D}.content.preview"), _noop)
    with pytest.raises(RegistryError, match="must be read-only"):
        r.seal()


def test_readonly_preview_passes_seal():
    r = ToolRegistry()
    r.register(_readonly("content.preview"), _noop)
    r.register(_tool(name="content.purge", reversibility="irreversible",
                     approval=ApprovalRule.mandatory(),
                     preview=f"{D}.content.preview"), _noop)
    r.seal()
    assert f"{D}.content.purge" in r.names()


def test_missing_preview_tool_is_caught_at_seal():
    r = ToolRegistry()
    r.register(_tool(name="content.purge", reversibility="irreversible",
                     approval=ApprovalRule.mandatory(),
                     preview=f"{D}.content.ghost"), _noop)
    with pytest.raises(RegistryError, match="not registered"):
        r.seal()


# ------------------------------------------------------------------ 补偿与信号

def test_missing_compensation_tool_is_caught_at_seal():
    r = ToolRegistry()
    r.register(_tool(name="fulfil.dispatch", reversibility="compensable",
                     compensation=Compensation(tool=f"{D}.fulfil.recall")),
               _noop)
    with pytest.raises(RegistryError, match="compensation"):
        r.seal()


def test_registered_compensation_passes_seal():
    r = ToolRegistry()
    r.register(_tool(name="fulfil.recall"), _noop)
    r.register(_tool(name="fulfil.dispatch", reversibility="compensable",
                     compensation=Compensation(tool=f"{D}.fulfil.recall")),
               _noop)
    r.seal()


def test_effect_signal_must_be_registered():
    """归因靠 effect_signals，指向不存在的信号 = 这个工具的效果永远测不出来。"""
    r = ToolRegistry()
    r.register(_tool(effect_signals=(f"{D}.ghost",)), _noop)
    with pytest.raises(RegistryError, match="effect signal"):
        r.seal()


def test_signal_cannot_be_registered_twice():
    r = ToolRegistry()
    r.register_signal(_signal())
    with pytest.raises(RegistryError, match="already registered"):
        r.register_signal(_signal())


def test_unknown_signal_lookup_raises():
    r = ToolRegistry()
    with pytest.raises(RegistryError, match="unknown signal"):
        r.signal(f"{D}.ghost")


# ------------------------------------------------------------------ 幂等键

def test_idempotency_key_without_placeholder_is_rejected():
    r = ToolRegistry()
    with pytest.raises(ContractError):
        r.register(_tool(idempotency_key="fixed"), _noop)


def test_render_idempotency_key_fills_placeholders():
    spec = _tool()
    key = render_idempotency_key(spec, {"run_id": "r1", "item_id": "i9"})
    assert key == "r1:i9"


def test_render_idempotency_key_raises_on_missing_field():
    """占位符缺失若被静默留空，两次不同动作会得到同一个键，
    第二次被当成重复跳过——表现是「动作莫名没执行」且日志无异常。"""
    spec = _tool()
    with pytest.raises(RegistryError, match="item_id"):
        render_idempotency_key(spec, {"run_id": "r1"})


# ------------------------------------------------------------------ 策略视图

def test_empty_allowlist_means_unrestricted_not_empty():
    """这个语义反直觉但已被生产依赖，不要顺手『修正』成空集。"""
    r = ToolRegistry()
    r.register(_tool(), _noop)
    r.register(_tool(name="stock.read"), _noop)
    r.seal()
    view = r.for_policy(_Policy(allowed=()))
    assert set(view.names) == {f"{D}.pricing.set", f"{D}.stock.read"}


def test_allowlist_filters_tools():
    r = ToolRegistry()
    r.register(_tool(), _noop)
    r.register(_tool(name="stock.read"), _noop)
    r.seal()
    view = r.for_policy(_Policy(allowed=[f"{D}.stock.read"]))
    assert view.names == (f"{D}.stock.read",)


def test_schemas_distinguish_none_from_empty_list():
    r = ToolRegistry()
    r.register(_tool(), _noop)
    r.seal()
    view = r.for_policy(_Policy())
    assert len(view.schemas(only=None)) == 1     # 不限定
    assert view.schemas(only=[]) == []           # 显式限定为空


def test_policy_can_tighten_approval_but_contract_still_wins():
    """并集不是覆盖：租户能把不需审批的提为需审批，
    但不能把契约要求审批的降级——否则不可逆动作会绕过闸门。"""
    r = ToolRegistry()
    r.register(_readonly("content.preview"), _noop)
    r.register(_tool(name="content.purge", reversibility="irreversible",
                     approval=ApprovalRule.mandatory(),
                     preview=f"{D}.content.preview"), _noop)
    r.register(_tool(name="stock.read", risk="low"), _noop)
    r.seal()

    view = r.for_policy(_Policy(forced=[f"{D}.stock.read"]))
    # 契约要求审批的动作，租户白名单管不着
    assert view.requires_approval(f"{D}.content.purge", {}) is True
    # 租户把低风险读操作提为需审批 —— 允许
    assert view.requires_approval(f"{D}.stock.read", {}) is True


def test_conditional_approval_is_evaluated_with_variables():
    r = ToolRegistry()
    r.register(_tool(approval=ApprovalRule.gated("amount_cents > 50000")),
               _noop)
    r.seal()
    view = r.for_policy(_Policy())
    name = f"{D}.pricing.set"
    assert view.requires_approval(name, {"amount_cents": 1000}) is False
    assert view.requires_approval(name, {"amount_cents": 90000}) is True


# ------------------------------------------------------------------ Domain Pack

def test_register_pack_loads_signals_and_tools():
    pack = DomainPack(
        name=D,
        tools=(_tool(), _readonly()),
        signals=(_signal(),),
        playbooks=(Playbook(
            id=f"{D}.pricing.recover", version=1, domain=D,
            trigger=Trigger.of(f"{D}.margin", "margin < 0.25"),
            activation_lag="0s", observation_window="7d", attribution="holdout",
            candidate_actions=(CandidateAction(tool=f"{D}.pricing.set"),),
            expected_effect=ExpectedEffect(signal=f"{D}.margin",
                                           direction="up", min_delta=0.02)),))
    r = ToolRegistry()
    r.register_pack(pack, handlers={f"{D}.pricing.set": _noop,
                                    f"{D}.pricing.preview": _noop})
    r.seal()
    assert r.signal(f"{D}.margin").origin == "internal"
    assert len(r.names()) == 2


def test_pack_without_handlers_fails_seal_loudly():
    """契约声明进来了但没接执行体，不能悄悄上线。"""
    pack = DomainPack(name=D, tools=(_tool(),), signals=(), playbooks=())
    r = ToolRegistry()
    r.register_pack(pack)
    with pytest.raises(RegistryError, match="no handler bound"):
        r.seal()


def test_registry_instances_do_not_share_state():
    """旧注册表用类变量，测试之间互相污染。实例化后必须互不影响。"""
    a, b = ToolRegistry(), ToolRegistry()
    a.register(_tool(), _noop)
    assert b.names() == ()
    assert isinstance(a.for_policy(_Policy()), PolicyView)
