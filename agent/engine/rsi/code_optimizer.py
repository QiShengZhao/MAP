"""L-D repeated-tool-sequence optimizer (3C3-1).

This module contains the domain-free part of the L-D last mile: facts from
``fact_tool_calls`` are reduced to deterministic repeated contiguous
sequences, and a proposed sequence can be wrapped as one composite tool.
The proposal is only a candidate.  Registration still requires a real
``ToolRegistry`` and the code path (sandbox -> Eval -> human review -> gate)
remains the only route to production.

The source is deliberately a protocol.  The Doris/PG fact reader belongs in
an infra adapter; accepting a list of dictionaries here must not make the
optimizer pretend that an in-memory fixture is production evidence.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable, Iterable, Protocol

from agent.engine.contracts import ApprovalRule, ContractError, ToolSpec
from agent.engine.registry import ToolRegistry


def ld_enabled_for(*, tenant_id: str, env: str) -> bool:
    """Return the explicit L-D rollout decision for a tenant/environment.

    The setting is intentionally read at call time so tests and Nacos reloads
    can change it without importing a second settings singleton.  Even when
    globally enabled, only ``sim`` and an explicit tenant allowlist are
    eligible; an empty allowlist therefore keeps the lane closed.
    """
    from map_platform.config import settings
    return bool(settings.RSI_LD_ENABLED and env == "sim"
                and tenant_id
                and tenant_id in set(settings.RSI_LD_TENANT_ALLOWLIST or ()))


def assert_ld_enabled(*, tenant_id: str, env: str) -> None:
    if not ld_enabled_for(tenant_id=tenant_id, env=env):
        raise PermissionError(
            "L-D generated-code lane is disabled for this tenant/environment; "
            "enable RSI_LD_ENABLED and add the tenant to the sim allowlist")


@dataclass(frozen=True)
class ToolCallFact:
    """Minimal projection of one ``fact_tool_calls`` row."""

    tenant_id: str
    run_id: str
    seq: int
    tool_name: str

    def __post_init__(self) -> None:
        if not self.tenant_id or not self.run_id or not self.tool_name:
            raise ContractError("tool-call fact needs tenant, run and tool")
        if self.seq < 0:
            raise ContractError("tool-call fact seq must be >= 0")


class FactToolCallSource(Protocol):
    """Reader boundary for the real ``fact_tool_calls`` table."""

    async def fetch(self, *, tenant_id: str, env: str,
                    since: datetime | None = None, limit: int = 10_000
                    ) -> Iterable[ToolCallFact]: ...


@dataclass(frozen=True)
class RepeatedToolSequence:
    """A contiguous sequence observed at least twice in one or more runs."""

    tenant_id: str
    tools: tuple[str, ...]
    occurrences: tuple[tuple[str, int], ...]

    def __post_init__(self) -> None:
        if not self.tenant_id or len(self.tools) < 2:
            raise ContractError("a repeated sequence needs tenant and >=2 tools")
        if not self.occurrences:
            raise ContractError("a repeated sequence needs occurrences")

    @property
    def occurrence_count(self) -> int:
        return len(self.occurrences)


def _coerce_fact(row: ToolCallFact | dict[str, Any] | Any) -> ToolCallFact:
    if isinstance(row, ToolCallFact):
        return row
    if isinstance(row, dict):
        get = row.get
    else:
        get = lambda key, default=None: getattr(row, key, default)
    tool = get("tool_name") or get("name") or get("tool")
    tenant = get("tenant_id")
    run = get("run_id")
    seq = get("seq")
    if seq is None:
        seq = get("sequence")
    return ToolCallFact(tenant_id=str(tenant or ""), run_id=str(run or ""),
                        seq=int(seq if seq is not None else -1),
                        tool_name=str(tool or ""))


def find_repeated_tool_sequences(
        facts: Iterable[ToolCallFact | dict[str, Any] | Any], *,
        min_occurrences: int = 2, min_length: int = 2,
        max_length: int = 5) -> tuple[RepeatedToolSequence, ...]:
    """Find repeated contiguous n-grams from fact rows.

    Sequences never cross a run boundary and a gap in ``seq`` breaks
    contiguity.  Results are ordered by occurrence count (descending), then
    sequence length (descending), then names, making candidate generation
    replayable and suitable for an audit record.
    """
    if min_occurrences < 2:
        raise ContractError("min_occurrences must be >= 2")
    if min_length < 2 or max_length < min_length:
        raise ContractError("sequence length bounds are invalid")
    grouped: dict[tuple[str, str], list[ToolCallFact]] = defaultdict(list)
    for raw in facts:
        fact = _coerce_fact(raw)
        grouped[(fact.tenant_id, fact.run_id)].append(fact)

    occurrences: dict[tuple[str, tuple[str, ...]], set[tuple[str, int]]] = defaultdict(set)
    for (tenant, run), rows in grouped.items():
        rows.sort(key=lambda item: item.seq)
        for start, first in enumerate(rows):
            names = [first.tool_name]
            for end in range(start + 1, min(len(rows), start + max_length)):
                previous, current = rows[end - 1], rows[end]
                if current.seq != previous.seq + 1:
                    break
                names.append(current.tool_name)
                if len(names) >= min_length:
                    occurrences[(tenant, tuple(names))].add((run, first.seq))
    found = [RepeatedToolSequence(tenant_id=tenant, tools=tools,
                                  occurrences=tuple(sorted(points)))
             for (tenant, tools), points in occurrences.items()
             if len(points) >= min_occurrences]
    return tuple(sorted(found, key=lambda item: (
        -item.occurrence_count, -len(item.tools), item.tenant_id, item.tools)))


async def find_repeated_from_fact_source(
        source: FactToolCallSource, *, tenant_id: str, env: str,
        since: datetime | None = None, min_occurrences: int = 2,
        min_length: int = 2, max_length: int = 5,
        limit: int = 10_000) -> tuple[RepeatedToolSequence, ...]:
    """Read real fact rows through the source boundary before detection."""
    if not tenant_id or env not in ("prod", "sim"):
        raise ContractError("fact sequence detection requires tenant_id and env")
    rows = await source.fetch(tenant_id=tenant_id, env=env, since=since,
                              limit=limit)
    return find_repeated_tool_sequences(
        rows, min_occurrences=min_occurrences, min_length=min_length,
        max_length=max_length)


_RISK_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}


@dataclass(frozen=True)
class CompositeToolProposal:
    """Candidate metadata produced from one repeated sequence."""

    sequence: RepeatedToolSequence
    spec: ToolSpec
    generated_by: str = "rsi"

    def __post_init__(self) -> None:
        if self.generated_by != "rsi":
            raise ContractError("L-D composite tools must be marked generated_by=rsi")
        if self.spec.version != 1:
            raise ContractError("a new composite tool must start at version 1")


def build_composite_proposal(
        sequence: RepeatedToolSequence, *, name: str,
        domain: str, risk_by_tool: dict[str, str] | None = None,
        description: str = "") -> CompositeToolProposal:
    """Create a safe read-only composite candidate from a repeated sequence.

    The default risk is the maximum risk of its constituent tools.  Callers
    may only raise that risk, never lower it.  Execution code and sandbox
    evidence are intentionally not accepted here; those belong to
    ``sandbox_bridge`` and ``code_path``.
    """
    risk_by_tool = risk_by_tool or {}
    risk = max((risk_by_tool.get(tool, "medium") for tool in sequence.tools),
               key=lambda item: _RISK_ORDER.get(item, -1))
    if risk not in _RISK_ORDER:
        raise ContractError(f"unknown constituent risk: {risk!r}")
    spec = ToolSpec(
        name=name, version=1, domain=domain,
        description=description or f"RSI composite of {', '.join(sequence.tools)}",
        input_schema={"type": "object", "properties": {}},
        output_schema={"type": "object"}, risk=risk,
        approval=ApprovalRule.mandatory() if risk in {"high", "critical"}
        else ApprovalRule.never(), reversibility="reversible",
        idempotency_key="{run_id}:" + name)
    return CompositeToolProposal(sequence=sequence, spec=spec)


def register_composite_tool(registry: ToolRegistry,
                            proposal: CompositeToolProposal,
                            handler: Callable[..., Awaitable[Any]], *,
                            apply_result: Any = None, job: Any = None,
                            sandbox: Any = None) -> None:
    """Register a generated candidate only after the complete L-D gate chain.

    The evidence arguments are mandatory at runtime (``None`` is rejected),
    not merely a caller convention.  A proposal alone can never enter a
    production registry: registration requires the exact applied
    ``ToolCodeApplyResult``, a closed ``OptimizationJob`` whose matching
    candidate has an applied record, and a passing ``SandboxReport``.  The
    matching checks prevent an approved candidate/tool from being swapped
    between jobs.
    """
    from agent.engine.rsi.code_path import SandboxReport, ToolCodeApplyResult
    from agent.engine.rsi.optimization_job import JobStatus, OptimizationJob

    if proposal.generated_by != "rsi":
        raise ContractError("untrusted composite proposal provenance")
    if not isinstance(apply_result, ToolCodeApplyResult) \
            or not apply_result.applied \
            or apply_result.gate_report is None \
            or not apply_result.gate_report.approved:
        raise ContractError(
            "composite registration requires an applied, approved "
            "ToolCodeApplyResult from the L-D gate")
    if not isinstance(sandbox, SandboxReport) or not sandbox.passed \
            or sandbox.tests_run < 1:
        raise ContractError(
            "composite registration requires passing sandbox evidence with "
            "at least one test")
    if not isinstance(job, OptimizationJob) \
            or job.status is not JobStatus.CLOSED:
        raise ContractError(
            "composite registration requires a closed OptimizationJob")
    if apply_result.change.new_tool != proposal.spec:
        raise ContractError(
            "applied tool does not match the composite proposal")
    matching = [candidate for candidate in job.candidates
                if candidate.descriptor.target == proposal.spec.name
                and candidate.payload.get("generated_by") == "rsi"]
    if len(matching) != 1:
        raise ContractError(
            "closed OptimizationJob must contain exactly one matching RSI "
            "composite candidate")
    candidate = matching[0]
    record = job.applied_record(candidate.candidate_id)
    if record is None or record.gate_report is not apply_result.gate_report:
        raise ContractError(
            "OptimizationJob applied record must contain the exact gate "
            "report used by the ToolCodeApplyResult")
    if record.confirmation is None:
        raise ContractError(
            "composite registration requires a human confirmation audit")
    registry.register(proposal.spec, handler)
