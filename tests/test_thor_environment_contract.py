import asyncio
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_production_requires_prod_agent_environment():
    from thor.governance.environment import validate_agent_environment

    assert validate_agent_environment("dev", "sim") == "sim"
    assert validate_agent_environment("production", "prod") == "prod"
    with pytest.raises(ValueError, match="THOR_AGENT_ENV"):
        validate_agent_environment("production", "sim")
    with pytest.raises(ValueError, match="THOR_AGENT_ENV"):
        validate_agent_environment("dev", "unknown")


def test_thor_api_and_worker_fail_before_starting_in_wrong_environment(monkeypatch):
    from thor_platform.config import settings
    from thor.platform.main import app as platform_app, lifespan as platform_lifespan
    from thor.main import app as agent_app, lifespan as agent_lifespan
    from thor.execution.worker import main as worker_main

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "THOR_AGENT_ENV", "sim")

    async def enter_lifespan(lifespan, app):
        async with lifespan(app):
            pass

    for lifespan, app in ((platform_lifespan, platform_app), (agent_lifespan, agent_app)):
        with pytest.raises(ValueError, match="THOR_AGENT_ENV"):
            asyncio.run(enter_lifespan(lifespan, app))
    with pytest.raises(ValueError, match="THOR_AGENT_ENV"):
        asyncio.run(worker_main())


def test_thor_deployments_explicitly_pass_agent_environment():
    production = (ROOT / ".env.production.example").read_text()
    assert "THOR_AGENT_ENV=prod" in production.splitlines()

    compose = yaml.safe_load((ROOT / "docker-compose.thor.yml").read_text())
    for service in ("api", "agent", "worker"):
        assert "THOR_AGENT_ENV" in compose["services"][service]["environment"]

    deployments = {
        doc["metadata"]["name"]: doc
        for doc in yaml.safe_load_all((ROOT / "thor/deploy/k8s.yaml").read_text())
        if doc and doc.get("kind") == "Deployment"
    }
    for service in ("api", "worker"):
        env = deployments[service]["spec"]["template"]["spec"]["containers"][0]["env"]
        assert any(row.get("name") == "THOR_AGENT_ENV" and row.get("value") == "prod"
                   for row in env)


def test_thor_k8s_processes_match_owned_packages_and_service_account():
    documents = [
        doc for doc in yaml.safe_load_all((ROOT / "thor/deploy/k8s.yaml").read_text())
        if doc
    ]
    accounts = {
        doc["metadata"]["name"] for doc in documents
        if doc.get("kind") == "ServiceAccount"
    }
    deployments = {
        doc["metadata"]["name"]: doc for doc in documents
        if doc.get("kind") == "Deployment"
    }
    expected = {
        "api": ["uvicorn", "thor.platform.main:app", "--host", "0.0.0.0", "--port", "8000"],
        "worker": ["python", "-m", "thor.execution.worker"],
        "scheduler": ["python", "-m", "thor.scheduling.scheduler"],
        "sandbox-reaper": ["python", "-m", "thor.llm_runtime.sandbox_reaper"],
        "billing-reporter": ["python", "-m", "thor.platform_services.billing_reporter"],
        "burn-monitor": ["python", "-m", "thor.platform_services.burn_monitor"],
    }
    for name, command in expected.items():
        spec = deployments[name]["spec"]["template"]["spec"]
        if "serviceAccountName" in spec:
            assert spec["serviceAccountName"] in accounts
        assert spec["containers"][0]["command"] == command
