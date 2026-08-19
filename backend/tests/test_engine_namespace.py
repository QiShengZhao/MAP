"""The engine is exposed only through its canonical package."""

import agent.engine.contracts as canonical_contracts
import agent.engine.rsi.guard as canonical_guard


def test_engine_namespace_is_canonical() -> None:
    assert canonical_contracts.__name__ == "agent.engine.contracts"
    assert canonical_guard.__name__ == "agent.engine.rsi.guard"
