"""Commerce integration cases retained after Thor owner-test migration."""
import pytest
from thor.engine.contracts import ContractError, DomainPack, Environment


@pytest.mark.parametrize("module", ["cart_recovery", "pricing"])
def test_commerce_packs_carry_a_working_environment(module):
    """带剧本的 pack 必须可仿真：工厂零参可造，实例满足 Environment 协议。"""
    import importlib
    pack = importlib.import_module(
        f"integration.commerce.packs.{module}").build_pack()
    assert pack.environment is not None, (
        f"{module} 带剧本却没有仿真环境——六件套缺第五件")
    env = pack.environment()
    assert isinstance(env, Environment), (
        f"{module} 的环境实例不满足 Environment 协议")
