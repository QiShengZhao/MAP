"""Protect the Agent microservice's API and worker ownership boundary."""

from __future__ import annotations

import importlib


def test_agent_service_exposes_execution_and_intelligence_apis() -> None:
    from thor.main import app

    paths = {route.path for route in app.routes}
    assert "/v1/runs/{run_id}" in paths
    assert "/v1/workflows" in paths
    assert "/v1/eval/suites" in paths
    assert "/v1/experiments" in paths
    assert "/v1/rsi/jobs" in paths


def test_worker_is_owned_by_agent_namespace() -> None:
    worker = importlib.import_module("thor.execution.worker")
    assert worker.__file__ is not None
    assert worker.__file__.replace("\\", "/").endswith("/thor/execution/worker.py")
