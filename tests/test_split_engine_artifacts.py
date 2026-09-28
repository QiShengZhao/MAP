"""Run the unchanged legacy purity gates against the relocated Thor artifacts."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "thor/tests/runtime_regression/test_engine_purity.py"
spec = spec_from_file_location("split_ci_legacy_engine_purity", SOURCE)
legacy = module_from_spec(spec)
sys.modules[spec.name] = legacy
spec.loader.exec_module(legacy)
# Only the physical source root moved. Keep every assertion, literal,
# allowlist entry and exact-line snapshot; stale/new pollution still fails.
legacy.ENGINE_ROOT = ROOT / "thor/engine"
CHECKS = [getattr(legacy, name) for name in sorted(vars(legacy)) if name.startswith("test_")]


@pytest.mark.parametrize("check", CHECKS, ids=lambda check: check.__name__)
def test_relocated_engine_artifact_gate(check):
    check()
