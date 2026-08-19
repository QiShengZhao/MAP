"""The Agent intelligence package owns the implementation namespace."""

from __future__ import annotations

import importlib

import pytest


def test_legacy_intelligence_modules_are_removed() -> None:
    module_names = (
        "drift",
        "operations",
        "lineage",
        "outcome.settler",
        "reward.compute",
        "experiment.analysis",
        "experiment.service",
    )

    for suffix in module_names:
        canonical = importlib.import_module(f"agent.intelligence.{suffix}")
        assert canonical.__file__ is not None
        assert "/agent/intelligence/" in canonical.__file__
        with pytest.raises(ModuleNotFoundError):
            legacy_name = ".".join(("app", "intelligence", suffix))
            importlib.import_module(legacy_name)


def test_experiment_public_api_is_available_from_canonical_namespace() -> None:
    canonical = importlib.import_module("agent.intelligence.experiment")

    for name in ("create_experiment", "assign_unit", "record_result"):
        assert callable(getattr(canonical, name))
