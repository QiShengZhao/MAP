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
