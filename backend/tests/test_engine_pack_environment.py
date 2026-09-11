"""DomainPack.environment：六件套的第五件回到契约内（批次 F · TOP#9）。"""
import pytest

from thor.engine.contracts import ContractError, DomainPack, Environment


def test_non_callable_environment_rejected():
    with pytest.raises(ContractError, match="environment"):
        DomainPack(name="alpha", tools=(), signals=(), playbooks=(),
                   environment="not-a-factory")


def test_environment_is_optional_for_tool_only_packs():
    from thor.packs.platform.tools import build_pack
    assert build_pack().environment is None


@pytest.mark.parametrize("module", ["cart_recovery", "pricing"])
def test_commerce_packs_carry_a_working_environment(module):
    """带剧本的 pack 必须可仿真：工厂零参可造，实例满足 Environment 协议。"""
    import importlib
    pack = importlib.import_module(
        f"MAPstore.packs.commerce.{module}").build_pack()
    assert pack.environment is not None, (
        f"{module} 带剧本却没有仿真环境——六件套缺第五件")
    env = pack.environment()
    assert isinstance(env, Environment), (
        f"{module} 的环境实例不满足 Environment 协议")
