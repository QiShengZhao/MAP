"""Run execution context decoupled from the SQLAlchemy ``Run`` row (3C6-2).

The runner still accepts the existing Run model at its persistence boundary, but
decision/agent execution code can carry this immutable identity and an explicit
effect ledger without reaching through ORM attributes.  This is the seam needed
by workflow agent nodes, where a WorkflowRun is not a Run row.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent.engine.failure.contracts import VersionQuadruple


@dataclass(frozen=True)
class RunIdentity:
    tenant_id: str
    run_id: str
    session_id: str = ""
    workspace_id: str = ""
    user_id: str = ""

    def __post_init__(self):
        if not self.tenant_id or not self.run_id:
            raise ValueError("tenant_id and run_id are required")


@dataclass(frozen=True)
class EffectSignal:
    name: str
    tool: str
    value: Any = None
    observed: bool = False
    observed_at: str = ""

    def __post_init__(self):
        if not self.name or not self.tool:
            raise ValueError("effect signal name and tool are required")


@dataclass
class EffectSignalLedger:
    """Run-local, append-only declarations and observations."""

    declarations: dict[str, tuple[str, ...]] = field(default_factory=dict)
    observations: list[EffectSignal] = field(default_factory=list)

    def declare(self, tool: str, signals: tuple[str, ...] | list[str]) -> None:
        if not tool:
            raise ValueError("tool is required")
        cleaned = tuple(dict.fromkeys(str(s) for s in signals if str(s)))
        self.declarations[tool] = cleaned

    def observe(self, signal: EffectSignal) -> None:
        if signal.observed is not True:
            raise ValueError("effect observations must be marked observed=True")
        declared = self.declarations.get(signal.tool, ())
        if signal.name not in declared:
            raise ValueError(
                f"effect signal {signal.name!r} was not declared by {signal.tool!r}")
        self.observations.append(signal)

    def snapshot(self) -> dict[str, Any]:
        return {
            "declarations": {k: list(v) for k, v in self.declarations.items()},
            "observations": [{"name": s.name, "tool": s.tool,
                              "value": s.value, "observed": s.observed,
                              "observed_at": s.observed_at}
                             for s in self.observations],
        }


@dataclass(frozen=True)
class RunExecutionContext:
    identity: RunIdentity
    versions: VersionQuadruple = field(default_factory=VersionQuadruple)
    effect_signals: EffectSignalLedger = field(default_factory=EffectSignalLedger)

    def event_context(self) -> dict[str, Any]:
        return {"run_id": self.identity.run_id,
                "tenant_id": self.identity.tenant_id,
                "effect_signals": self.effect_signals.snapshot(),
                "version_quadruple": {
                    "prompt_version": self.versions.prompt_version,
                    "model_version": self.versions.model_version,
                    "playbook_version": self.versions.playbook_version,
                    "tool_version": self.versions.tool_version,
                }}
