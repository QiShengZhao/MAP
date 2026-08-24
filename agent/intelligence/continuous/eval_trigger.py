"""Narrow, injected event boundary for 3G0 continuous evaluation.

The authoritative path remains ``ContinuousEvalService`` and its injected
``ContinuousEvalRegistryAdapter``.  This module only validates the frozen
DOMAIN_EVENT_V1-shaped trigger envelope, protects event-id replay semantics,
and exposes injected ack/nack callbacks.  It intentionally creates no Kafka
consumer, cron job, thread, or wall-clock loop.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Mapping, Protocol

from agent.intelligence.continuous.eval import (
    ContinuousEvalReport,
    ContinuousEvalService,
    TriggerEvent,
)


EVENT_TYPE_TO_TRIGGER = {"scheduled_eval": "scheduled", "drift_eval": "drift"}
_ENVELOPE_FIELDS = frozenset({
    "event_id", "schema_version", "trace_id", "aggregate_type",
    "aggregate_id", "tenant_id", "event_type", "occurred_at", "payload", "env",
})
_PAYLOAD_FIELDS = frozenset({
    "suite_id", "suite_key", "suite_version", "trigger_source",
    "trigger_version",
})
_DRIFT_PAYLOAD_FIELDS = _PAYLOAD_FIELDS | {"drift_kind"}
_STABLE_STATUSES = frozenset({"no_regression", "insufficient_baseline"})
_REPLAY_RECEIPT_FIELDS = frozenset({
    "event_id", "fingerprint", "scope", "status", "run_id", "lineage",
})
_PERMANENT_NACK_CODES = frozenset({
    "event_id_required", "event_id_unsafe", "schema_version_invalid",
    "trace_id_required", "trace_id_unsafe", "aggregate_type_required",
    "aggregate_type_invalid", "aggregate_id_required", "aggregate_id_unsafe",
    "aggregate_suite_scope_conflict", "tenant_id_required", "tenant_id_unsafe",
    "env_required", "env_unknown", "event_type_required", "event_type_unknown",
    "occurred_at_required", "occurred_at_invalid", "occurred_at_timezone_required",
    "envelope_object_required", "envelope_unknown_fields", "envelope_missing_fields",
    "payload_invalid_json", "payload_object_required", "payload_unknown_fields",
    "payload_missing_fields", "suite_id_required", "suite_id_unsafe",
    "suite_key_required", "suite_key_unsafe", "suite_version_invalid",
    "trigger_source_required", "trigger_source_unsafe", "trigger_version_required",
    "trigger_version_unsafe", "drift_kind_required", "drift_kind_unsafe",
    "registry_scope_rejected", "registry_replay_receipt_invalid",
    "authority_durable_receipt_mismatch", "event_id_payload_conflict",
})
_SENSITIVE_LINEAGE_MARKERS = (
    "token", "password", "secret", "credential", "authorization",
    "api_key", "apikey", "private_key", "privatekey",
)


class EvalTriggerError(ValueError):
    """Stable public failure code; never contain an upstream exception message."""


class RegistryScopeAuthority(Protocol):
    async def validate_trigger_scope(
        self, *, event: TriggerEvent, suite_id: str,
    ) -> Any: ...


@dataclass(frozen=True)
class EvalTriggerNack:
    """Transport-neutral negative disposition for the injected consumer seam."""

    event_id: str
    code: str
    retryable: bool


@dataclass(frozen=True)
class EvalTriggerReceipt:
    """A durable-authority receipt safe to retain in delivery logs."""

    event_id: str
    fingerprint: str
    scope: tuple[str, str, str, str, int]
    status: str
    run_id: str
    lineage: Mapping[str, str]
    replayed: bool = False


Ack = Callable[[EvalTriggerReceipt], Any]
Nack = Callable[[EvalTriggerNack], Any]


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EvalTriggerError(f"{name}_required")
    return value.strip()


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise EvalTriggerError(f"{name}_invalid")
    return value


def _lineage_text(value: Any, name: str) -> str:
    """Keep persisted trigger explanations as labels, never credential values."""
    text = _required_text(value, name)
    lowered = text.lower()
    if (len(text) > 128 or any(marker in lowered for marker in _SENSITIVE_LINEAGE_MARKERS)
            or "://" in text or "@" in text):
        raise EvalTriggerError(f"{name}_unsafe")
    return text


def _parse_occurred_at(value: Any) -> datetime:
    raw = _required_text(value, "occurred_at")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvalTriggerError("occurred_at_invalid") from exc
    if parsed.tzinfo is None:
        raise EvalTriggerError("occurred_at_timezone_required")
    return parsed


def _payload(value: Any) -> Mapping[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise EvalTriggerError("payload_invalid_json") from exc
    if not isinstance(value, Mapping):
        raise EvalTriggerError("payload_object_required")
    return value


def _fingerprint(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("utf-8")).hexdigest()


async def _invoke(callback: Callable[[Any], Any], value: Any) -> None:
    result = callback(value)
    if inspect.isawaitable(result):
        await result


async def _ack(callback: Ack, receipt: EvalTriggerReceipt) -> None:
    """A transport failure is neither an authority failure nor a nack."""
    try:
        await _invoke(callback, receipt)
    except Exception as exc:
        raise EvalTriggerError("ack_failed") from exc


def _scope_failure_is_permanent(exc: Exception) -> bool:
    # Registry scope mismatches are data errors; a transient DB/adapter outage
    # must remain retryable.  Keep the classification code-only and secret-free.
    code = str(exc)
    return code in {
        "tenant_scope_conflict", "suite_version_not_found",
        "case_version_not_found", "case_not_in_suite", "suite_id_scope_conflict",
        "event_replay_receipt_invalid", "event_replay_receipt_ambiguous",
    }


class ContinuousEvalTriggerConsumer:
    """Consume one frozen trigger envelope through existing eval authorities.

    A deployed event consumer must give ``ContinuousEvalService`` a zero
    dedupe window: transport event-id replay is handled here, while every new
    event must reach the registry-backed authority and obtain its own receipt.
    """

    def __init__(self, *, continuous_eval: ContinuousEvalService | Any,
                 registry_scope: RegistryScopeAuthority | Any) -> None:
        if not callable(getattr(continuous_eval, "handle", None)):
            raise EvalTriggerError("continuous_eval_handle_required")
        if not callable(getattr(registry_scope, "validate_trigger_scope", None)):
            raise EvalTriggerError("registry_scope_authority_required")
        dedupe_window = getattr(continuous_eval, "dedupe_window", None)
        if dedupe_window is not None and dedupe_window != timedelta(0):
            raise EvalTriggerError("event_consumer_requires_zero_dedupe_window")
        self.continuous_eval = continuous_eval
        self.registry_scope = registry_scope
        self._receipts: dict[str, EvalTriggerReceipt] = {}

    @staticmethod
    def _decode(envelope: Mapping[str, Any]) -> tuple[TriggerEvent, str, str, str, dict[str, str], str]:
        if not isinstance(envelope, Mapping):
            raise EvalTriggerError("envelope_object_required")
        fields = set(envelope)
        if fields != _ENVELOPE_FIELDS:
            unknown = fields - _ENVELOPE_FIELDS
            missing = _ENVELOPE_FIELDS - fields
            raise EvalTriggerError(
                "envelope_unknown_fields" if unknown else "envelope_missing_fields")
        event_id = _lineage_text(envelope["event_id"], "event_id")
        if (isinstance(envelope["schema_version"], bool) or
                not isinstance(envelope["schema_version"], int) or
                envelope["schema_version"] != 1):
            raise EvalTriggerError("schema_version_invalid")
        trace_id = _lineage_text(envelope["trace_id"], "trace_id")
        if _required_text(envelope["aggregate_type"], "aggregate_type") != "eval_suite":
            raise EvalTriggerError("aggregate_type_invalid")
        aggregate_type = "eval_suite"
        event_type = _required_text(envelope["event_type"], "event_type")
        trigger = EVENT_TYPE_TO_TRIGGER.get(event_type)
        if trigger is None:
            raise EvalTriggerError("event_type_unknown")
        tenant_id = _lineage_text(envelope["tenant_id"], "tenant_id")
        env = _required_text(envelope["env"], "env")
        if env not in {"sim", "prod"}:
            raise EvalTriggerError("env_unknown")
        occurred_at = _parse_occurred_at(envelope["occurred_at"])
        payload = _payload(envelope["payload"])
        expected_payload_fields = (
            _DRIFT_PAYLOAD_FIELDS if trigger == "drift" else _PAYLOAD_FIELDS)
        if set(payload) != expected_payload_fields:
            raise EvalTriggerError(
                "payload_unknown_fields" if set(payload) - expected_payload_fields
                else "payload_missing_fields")
        suite_id = _lineage_text(payload["suite_id"], "suite_id")
        aggregate_id = _lineage_text(envelope["aggregate_id"], "aggregate_id")
        if aggregate_id != suite_id:
            raise EvalTriggerError("aggregate_suite_scope_conflict")
        suite_key = _lineage_text(payload["suite_key"], "suite_key")
        suite_version = _positive_int(payload["suite_version"], "suite_version")
        source = _lineage_text(payload["trigger_source"], "trigger_source")
        source_version = _lineage_text(payload["trigger_version"], "trigger_version")
        drift_kind = (
            _lineage_text(payload["drift_kind"], "drift_kind") if trigger == "drift" else "")
        canonical = {
            "event_id": event_id, "schema_version": 1, "trace_id": trace_id,
            "aggregate_type": aggregate_type, "aggregate_id": aggregate_id,
            "event_type": event_type, "tenant_id": tenant_id, "env": env,
            "occurred_at": occurred_at.isoformat(), "suite_id": suite_id,
            "suite_key": suite_key, "suite_version": suite_version,
            "trigger_source": source, "trigger_version": source_version,
            "drift_kind": drift_kind,
        }
        envelope_fingerprint = _fingerprint(canonical)
        metadata = {
            "trigger_source": source, "trigger_version": source_version,
            "trigger_schema_version": "1", "trigger_trace_id": trace_id,
            "trigger_aggregate_type": aggregate_type,
            "trigger_aggregate_id": aggregate_id,
            "trigger_envelope_fingerprint": envelope_fingerprint,
        }
        event = TriggerEvent(
            event_id=event_id, tenant_id=tenant_id, env=env, suite_key=suite_key,
            suite_version=suite_version, trigger=trigger, occurred_at=occurred_at,
            drift_kind=drift_kind, metadata=metadata)
        lineage = {
            "trigger_event_id": event_id, "event_type": event_type,
            "trigger": trigger, "trigger_source": source,
            "trigger_version": source_version,
            "occurred_at": occurred_at.isoformat(),
        }
        if drift_kind:
            lineage["drift_kind"] = drift_kind
        return event, suite_id, event_id, envelope_fingerprint, lineage, event_type

    @staticmethod
    def _stable_report(report: Any, event: TriggerEvent) -> tuple[str, str]:
        if not isinstance(report, ContinuousEvalReport):
            raise EvalTriggerError("authority_report_invalid")
        if report.status not in _STABLE_STATUSES or report.deduplicated:
            raise EvalTriggerError("authority_not_stable")
        if report.run is None or report.result is None:
            raise EvalTriggerError("authority_receipt_missing")
        expected = event.scope
        if ((report.run.tenant_id, report.run.env, report.run.suite_key,
             report.run.suite_version) != expected or
                (report.result.tenant_id, report.result.env, report.result.suite_key,
                 report.result.suite_version) != expected or
                report.run.trigger_event_id != event.event_id):
            raise EvalTriggerError("authority_scope_mismatch")
        return report.status, report.run.run_id

    @staticmethod
    def _durable_replay_receipt(*, value: Any, event: TriggerEvent,
                                suite_id: str, fingerprint: str,
                                lineage: Mapping[str, str]) -> EvalTriggerReceipt:
        """Accept only an exact, scope-bound Registry replay receipt.

        The consumer deliberately does not treat a bare ``status``/``run_id``
        mapping as proof that a prior evaluation is durable.  The injected
        EvalRegistry authority must echo the immutable delivery envelope and
        its complete resolved suite scope before a new consumer can ack a
        replay without calling the runner.
        """
        if not isinstance(value, Mapping) or set(value) != _REPLAY_RECEIPT_FIELDS:
            raise EvalTriggerError("registry_replay_receipt_invalid")
        expected_scope = (event.tenant_id, event.env, suite_id,
                          event.suite_key, event.suite_version)
        receipt_scope = value["scope"]
        if (not isinstance(receipt_scope, tuple) or
                receipt_scope != expected_scope):
            raise EvalTriggerError("registry_replay_receipt_invalid")
        if (value["event_id"] != event.event_id or
                value["fingerprint"] != fingerprint or
                value["status"] not in _STABLE_STATUSES or
                not isinstance(value["run_id"], str) or
                not value["run_id"].strip() or
                not isinstance(value["lineage"], Mapping) or
                dict(value["lineage"]) != event.as_lineage()):
            raise EvalTriggerError("registry_replay_receipt_invalid")
        # Run ids leave this authority in the transport receipt and must not
        # carry a credential-shaped value even if an injected authority is
        # faulty or hostile.
        try:
            _lineage_text(value["run_id"], "registry_replay_run_id")
        except EvalTriggerError as exc:
            raise EvalTriggerError("registry_replay_receipt_invalid") from exc
        return EvalTriggerReceipt(
            event_id=event.event_id, fingerprint=fingerprint,
            scope=expected_scope, status=value["status"],
            run_id=value["run_id"].strip(), lineage=dict(lineage))

    async def _registry_validation(self, *, event: TriggerEvent,
                                   suite_id: str) -> Any:
        """Read the existing Registry authority without treating reports as proof."""
        try:
            validated = self.registry_scope.validate_trigger_scope(
                event=event, suite_id=suite_id)
            return await validated if inspect.isawaitable(validated) else validated
        except EvalTriggerError:
            raise
        except Exception as exc:
            if str(exc) == "event_id_payload_conflict":
                raise EvalTriggerError("event_id_payload_conflict") from exc
            if _scope_failure_is_permanent(exc):
                raise EvalTriggerError("registry_scope_rejected") from exc
            raise EvalTriggerError("registry_scope_unavailable") from exc

    async def _nack(self, *, nack: Nack, event_id: str, code: str,
                    retryable: bool) -> None:
        await _invoke(nack, EvalTriggerNack(
            event_id=event_id, code=code, retryable=retryable))

    async def consume(self, envelope: Mapping[str, Any], *, ack: Ack,
                      nack: Nack) -> EvalTriggerReceipt:
        """Process one already-decoded domain event; no transport is created."""
        if not callable(ack) or not callable(nack):
            raise EvalTriggerError("ack_nack_required")
        event_id = ""
        try:
            event, suite_id, event_id, fingerprint, lineage, _event_type = self._decode(envelope)
            existing = self._receipts.get(event_id)
            if existing is not None:
                if existing.fingerprint != fingerprint:
                    raise EvalTriggerError("event_id_payload_conflict")
                validated = await self._registry_validation(event=event, suite_id=suite_id)
                if validated is None:
                    raise EvalTriggerError("registry_durable_receipt_missing")
                durable = self._durable_replay_receipt(
                    value=validated, event=event, suite_id=suite_id,
                    fingerprint=fingerprint, lineage=lineage)
                if durable != existing:
                    raise EvalTriggerError("registry_replay_receipt_invalid")
                await _ack(ack, existing)
                return existing
            validated = await self._registry_validation(event=event, suite_id=suite_id)
            if validated is not None:
                receipt = self._durable_replay_receipt(
                    value=validated, event=event, suite_id=suite_id,
                    fingerprint=fingerprint, lineage=lineage)
                self._receipts[event_id] = receipt
                await _ack(ack, receipt)
                return receipt
            try:
                report = self.continuous_eval.handle(event)
                if inspect.isawaitable(report):
                    report = await report
                status, run_id = self._stable_report(report, event)
            except EvalTriggerError:
                raise
            except Exception as exc:
                raise EvalTriggerError("authority_unavailable") from exc
            # A report can only describe the attempt. The Registry must now
            # read back a committed, exact receipt before this delivery can
            # become observable or be cached for an ack retry.
            durable_value = await self._registry_validation(
                event=event, suite_id=suite_id)
            if durable_value is None:
                raise EvalTriggerError("registry_durable_receipt_missing")
            receipt = self._durable_replay_receipt(
                value=durable_value, event=event, suite_id=suite_id,
                fingerprint=fingerprint, lineage=lineage)
            if receipt.status != status or receipt.run_id != run_id:
                raise EvalTriggerError("authority_durable_receipt_mismatch")
            # Ack is last: callers can only observe successful delivery after
            # Registry readback, not merely after a service-level report.
            self._receipts[event_id] = receipt
            await _ack(ack, receipt)
            return receipt
        except EvalTriggerError as exc:
            if str(exc) == "ack_failed":
                # Registry authority already persisted the receipt.  A broker
                # retry must replay/ack that receipt, never route it through a
                # semantic nack as if reevaluation were safe.
                raise
            retryable = str(exc) not in _PERMANENT_NACK_CODES
            await self._nack(nack=nack, event_id=event_id, code=str(exc),
                             retryable=retryable)
            raise


__all__ = [
    "ContinuousEvalTriggerConsumer", "EvalTriggerError", "EvalTriggerNack",
    "EvalTriggerReceipt", "EVENT_TYPE_TO_TRIGGER", "RegistryScopeAuthority",
]
