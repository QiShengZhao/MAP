"""3H local load, restore, ACL and chaos contract drills."""
from __future__ import annotations

import hashlib

import pytest

from agent.intelligence.governance.local_hardening import (
    CHAOS_SCENARIOS,
    HardeningScope,
    LocalAclDrill,
    LocalBackupRestoreDrill,
    LocalChaosDrill,
    LocalHardeningError,
    LocalLoadDrill,
)


def _scope() -> HardeningScope:
    return HardeningScope(
        tenant_id="hardening-phase3", env="sim", run_id="local-drill-1")


class _Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        value = self.value
        self.value += 0.001
        return value


class _LoadOperation:
    def __init__(self, *, fail_at: int | None = None) -> None:
        self.fail_at = fail_at
        self.calls: list[int] = []

    async def execute(self, *, scope, sequence):
        self.calls.append(sequence)
        if sequence == self.fail_at:
            raise RuntimeError("provider details must not escape")
        return {
            "scope_fingerprint": scope.fingerprint,
            "sequence": sequence,
            "completed": True,
        }


class _Cleanup:
    def __init__(self, *, remaining: int = 0) -> None:
        self.remaining = remaining
        self.calls = 0

    async def execute(self, *, scope):
        self.calls += 1
        return {
            "scope_fingerprint": scope.fingerprint,
            "deleted": True,
            "readback_count": self.remaining,
        }


@pytest.mark.parametrize("tenant,env", [
    ("tenant-1", "sim"), ("hardening-phase3", "prod"),
])
def test_scope_requires_dedicated_sim_tenant(tenant, env):
    with pytest.raises(LocalHardeningError, match="dedicated sim tenant"):
        HardeningScope(tenant_id=tenant, env=env, run_id="run-1")


@pytest.mark.asyncio
async def test_load_drill_measures_p95_and_requires_cleanup_readback():
    operation, cleanup = _LoadOperation(), _Cleanup()
    result = await LocalLoadDrill(
        operation, cleanup, clock=_Clock()).run(
            _scope(), iterations=20, p95_limit_ms=2.0)

    assert result.passed is True
    assert result.failures == 0 and result.cleanup_verified is True
    assert result.p95_ms == pytest.approx(1.0)
    assert operation.calls == list(range(20)) and cleanup.calls == 1


@pytest.mark.asyncio
async def test_load_failure_is_bounded_and_cleanup_still_runs():
    operation, cleanup = _LoadOperation(fail_at=3), _Cleanup(remaining=1)
    result = await LocalLoadDrill(
        operation, cleanup, clock=_Clock()).run(
            _scope(), iterations=5, p95_limit_ms=2.0)

    assert result.passed is False and result.failures == 1
    assert result.cleanup_verified is False and cleanup.calls == 1
    assert "provider" not in repr(result).lower()


class _Snapshotter:
    async def snapshot(self, *, scope):
        return {
            "backup_id": "backup-1",
            "scope_fingerprint": scope.fingerprint,
            "manifest_sha256": hashlib.sha256(b"manifest").hexdigest(),
            "object_count": 7,
        }


class _Restorer:
    def __init__(self, *, mutate: bool = False) -> None:
        self.mutate = mutate

    async def restore(self, *, scope, snapshot):
        return {
            **snapshot,
            "scope_fingerprint": scope.fingerprint,
            "manifest_sha256": (
                "0" * 64 if self.mutate else snapshot["manifest_sha256"]),
            "restored": True,
            "readback_verified": True,
        }


@pytest.mark.asyncio
async def test_backup_restore_requires_exact_manifest_and_readback():
    passed = await LocalBackupRestoreDrill(
        _Snapshotter(), _Restorer()).run(_scope())
    changed = await LocalBackupRestoreDrill(
        _Snapshotter(), _Restorer(mutate=True)).run(_scope())

    assert passed.passed is True and passed.object_count == 7
    assert changed.passed is False


class _Authorizer:
    def __init__(self, *, open_case: str | None = None) -> None:
        self.open_case = open_case

    async def authorize(self, *, scope, case):
        assert scope.env == "sim"
        if case == self.open_case:
            return True
        return case == "same_scope_read"


@pytest.mark.asyncio
async def test_acl_drill_requires_all_unsafe_cases_denied():
    strict = await LocalAclDrill(_Authorizer()).run(_scope())
    open_acl = await LocalAclDrill(
        _Authorizer(open_case="cross_tenant_read")).run(_scope())

    assert strict.passed is True and strict.denied_unsafe == 5
    assert open_acl.passed is False and open_acl.denied_unsafe == 4


class _ChaosAuthority:
    def __init__(self, *, fail_recovery: str | None = None) -> None:
        self.fail_recovery = fail_recovery
        self.stopped: list[str] = []

    async def inject(self, *, scope, scenario):
        return {
            "scope_fingerprint": scope.fingerprint,
            "scenario": scenario,
            "injected": True,
        }

    async def recover(self, *, scope, scenario):
        if scenario == self.fail_recovery:
            raise RuntimeError("infrastructure details")
        signals = {
            "consumer_outage": "replay_completed",
            "doris_unavailable": "degraded_without_transaction_impact",
            "training_interruption": "checkpoint_resumed",
            "settler_lag": "backlog_cleared",
        }
        return {
            "scope_fingerprint": scope.fingerprint,
            "scenario": scenario,
            "healthy": True,
            signals[scenario]: True,
        }

    async def stop(self, *, scope, scenario):
        assert scope.fingerprint
        self.stopped.append(scenario)
        return True


@pytest.mark.asyncio
async def test_chaos_four_scenarios_recover_and_always_stop():
    authority = _ChaosAuthority()
    results = await LocalChaosDrill(authority).run_all(_scope())

    assert tuple(result.scenario for result in results) == CHAOS_SCENARIOS
    assert all(result.passed for result in results)
    assert authority.stopped == list(CHAOS_SCENARIOS)

    failing = _ChaosAuthority(fail_recovery="training_interruption")
    result = await LocalChaosDrill(failing).run(
        _scope(), "training_interruption")
    assert result.passed is False and result.stopped is True
    assert result.recovered is False and failing.stopped == ["training_interruption"]
