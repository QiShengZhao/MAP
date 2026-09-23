"""RunState 检查点（崩溃续跑 + pause/resume + 大 history S3 溢出）。"""
import json
import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from thor_platform.config import settings
from thor.domain.models import RunState
from thor_platform.object_storage import object_storage

log = logging.getLogger("runtime.state")

CHECKPOINT_SCHEMA_VERSION = 4

_PENDING_BATCH_FIELDS = frozenset({
    "schema_version", "turn", "assistant_message", "calls", "cursor", "evidence",
})
_PENDING_CALL_FIELDS = frozenset({"id", "name", "args", "state", "result"})
_PENDING_CALL_STATES = frozenset({"pending", "waiting", "completed"})
_COMPLETED_RECEIPT_FIELDS = frozenset({"schema_version", "batch"})


class StaleCheckpoint(RuntimeError):
    """The checkpoint changed after the caller read its expected version."""


def _reject_non_string_mapping_keys(value, *, field: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{field} mapping keys must be strings")
            _reject_non_string_mapping_keys(item, field=field)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_non_string_mapping_keys(item, field=field)


def _json_safe_copy(value, *, field: str):
    """Return a detached JSON representation and reject lossy/non-finite data."""
    _reject_non_string_mapping_keys(value, field=field)
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        return json.loads(encoded)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must contain JSON-serializable data") from exc


def _require_non_negative_int(value, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def normalize_pending_tool_batch(
        batch: dict | None, *, _allow_completed: bool = False) -> dict | None:
    """Validate and detach the schema-1 pending tool batch contract.

    The cursor always identifies the current unfinished call. Calls before it
    are completed with durable results, the current call is pending or waiting,
    and later calls remain pending. A fully completed batch is accepted only by
    the completed-receipt validator; live pending state must identify an
    unfinished call.
    """
    if batch is None:
        return None
    if not isinstance(batch, dict):
        raise TypeError("pending_tool_batch must be an object or null")

    normalized = _json_safe_copy(batch, field="pending_tool_batch")
    fields = set(normalized)
    missing = _PENDING_BATCH_FIELDS - fields
    unexpected = fields - _PENDING_BATCH_FIELDS
    if missing:
        raise ValueError(
            f"pending_tool_batch missing fields: {', '.join(sorted(missing))}"
        )
    if unexpected:
        raise ValueError(
            f"pending_tool_batch has unexpected fields: {', '.join(sorted(unexpected))}"
        )
    if (isinstance(normalized["schema_version"], bool)
            or not isinstance(normalized["schema_version"], int)
            or normalized["schema_version"] != 1):
        raise ValueError("pending_tool_batch.schema_version must be integer 1")
    _require_non_negative_int(normalized["turn"], field="pending_tool_batch.turn")
    if not isinstance(normalized["assistant_message"], dict):
        raise ValueError("pending_tool_batch.assistant_message must be an object")

    calls = normalized["calls"]
    if not isinstance(calls, list) or not calls:
        raise ValueError("pending_tool_batch.calls must be a non-empty array")
    cursor = _require_non_negative_int(
        normalized["cursor"], field="pending_tool_batch.cursor",
    )
    fully_completed = cursor == len(calls)
    if cursor > len(calls) or (fully_completed and not _allow_completed):
        raise ValueError("pending_tool_batch.cursor must identify an unfinished call")

    call_ids: set[str] = set()
    completed_ids: set[str] = set()
    for index, call in enumerate(calls):
        if not isinstance(call, dict):
            raise ValueError(f"pending_tool_batch.calls[{index}] must be an object")
        call_fields = set(call)
        missing_call_fields = _PENDING_CALL_FIELDS - call_fields
        unexpected_call_fields = call_fields - _PENDING_CALL_FIELDS
        if missing_call_fields:
            raise ValueError(
                f"pending_tool_batch.calls[{index}] missing fields: "
                f"{', '.join(sorted(missing_call_fields))}"
            )
        if unexpected_call_fields:
            raise ValueError(
                f"pending_tool_batch.calls[{index}] has unexpected fields: "
                f"{', '.join(sorted(unexpected_call_fields))}"
            )

        call_id = call["id"]
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError(f"pending_tool_batch.calls[{index}].id must be non-empty")
        if call_id in call_ids:
            raise ValueError(f"duplicate pending tool call id: {call_id}")
        call_ids.add(call_id)
        if not isinstance(call["name"], str) or not call["name"].strip():
            raise ValueError(f"pending_tool_batch.calls[{index}].name must be non-empty")
        if not isinstance(call["args"], dict):
            raise ValueError(f"pending_tool_batch.calls[{index}].args must be an object")
        if call["state"] not in _PENDING_CALL_STATES:
            raise ValueError(f"pending_tool_batch.calls[{index}].state is invalid")

        result = call["result"]
        if call["state"] == "completed":
            if not isinstance(result, dict):
                raise ValueError(
                    "completed pending tool call result must be an object with "
                    "tool_call_id"
                )
            result_call_id = result.get("tool_call_id")
            if not isinstance(result_call_id, str) or not result_call_id.strip():
                raise ValueError("tool result tool_call_id must be non-empty")
            if result_call_id != call_id:
                raise ValueError("tool result must belong to its pending tool call")
            completed_ids.add(call_id)
        elif result is not None:
            raise ValueError("unfinished pending tool call cannot have a result")

        if index < cursor and call["state"] != "completed":
            raise ValueError("calls before pending_tool_batch.cursor must be completed")
        if index == cursor and call["state"] not in {"pending", "waiting"}:
            raise ValueError("pending_tool_batch.cursor must identify an unfinished call")
        if index > cursor and call["state"] != "pending":
            raise ValueError("calls after pending_tool_batch.cursor must be pending")

    evidence = normalized["evidence"]
    if not isinstance(evidence, list):
        raise ValueError("pending_tool_batch.evidence must be an array")
    for index, entry in enumerate(evidence):
        if not isinstance(entry, dict):
            raise ValueError(f"pending_tool_batch.evidence[{index}] must be an object")
        tool_call_id = entry.get("tool_call_id")
        if not isinstance(tool_call_id, str) or not tool_call_id.strip():
            raise ValueError(
                f"pending_tool_batch.evidence[{index}].tool_call_id must be non-empty"
            )
        if tool_call_id not in call_ids:
            raise ValueError("pending tool evidence references an unknown tool call")
        if tool_call_id not in completed_ids:
            raise ValueError("pending tool evidence requires a completed tool call")
    return normalized


def normalize_completed_tool_batch_receipt(receipt: dict | None) -> dict | None:
    """Validate and detach the schema-1 durable final-batch receipt."""
    if receipt is None:
        return None
    if not isinstance(receipt, dict):
        raise TypeError("completed tool batch receipt must be an object or null")
    normalized = _json_safe_copy(
        receipt, field="completed tool batch receipt",
    )
    fields = set(normalized)
    if fields != _COMPLETED_RECEIPT_FIELDS:
        raise ValueError(
            "completed tool batch receipt must contain schema_version and batch"
        )
    schema_version = normalized["schema_version"]
    if (isinstance(schema_version, bool)
            or not isinstance(schema_version, int)
            or schema_version != 1):
        raise ValueError("completed tool batch receipt schema_version must be integer 1")
    batch = normalize_pending_tool_batch(
        normalized["batch"], _allow_completed=True,
    )
    if batch is None or batch["cursor"] != len(batch["calls"]):
        raise ValueError("completed tool batch receipt must contain a completed batch")
    return {"schema_version": 1, "batch": batch}


def _checkpoint_schema(data: dict) -> int:
    if "_schema" not in data:
        return 1
    schema = data["_schema"]
    if (isinstance(schema, bool) or not isinstance(schema, int)
            or not 1 <= schema <= CHECKPOINT_SCHEMA_VERSION):
        raise ValueError("checkpoint _schema must be an integer from 1 to 4")
    return schema


def _validate_checkpoint_batch_turn(data: dict) -> None:
    batch = data.get("pending_tool_batch")
    receipt = data.get("completed_tool_batch_receipt")
    if batch is None and receipt is None:
        return

    outer_turns = []
    for field in ("iteration", "turn"):
        if field not in data:
            continue
        value = data[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("batch turn must match checkpoint turn")
        outer_turns.append(value)
    if not outer_turns or any(value != outer_turns[0] for value in outer_turns):
        raise ValueError("batch turn must match checkpoint turn")

    batch_turn = (batch["turn"] if batch is not None
                  else receipt["batch"]["turn"])
    if batch_turn != outer_turns[0]:
        raise ValueError("batch turn must match checkpoint turn")


def utcnow_naive() -> datetime:
    return datetime.utcnow()


class Checkpoint:
    def __init__(self, run_id: str, tenant_id: str, data: dict,
                 version: int | None = None):
        self.run_id, self.tenant_id, self.data, self.version = run_id, tenant_id, data, version


def publish_checkpoint(target: Checkpoint, candidate: Checkpoint) -> Checkpoint:
    """Publish a detached persisted candidate after its transaction commits."""
    if not isinstance(target, Checkpoint) or not isinstance(candidate, Checkpoint):
        raise TypeError("checkpoint publication requires Checkpoint objects")
    if (target.run_id != candidate.run_id
            or target.tenant_id != candidate.tenant_id):
        raise ValueError("checkpoint publication identity mismatch")
    expected_version = (target.version or 0) + 1
    if candidate.version != expected_version:
        raise StaleCheckpoint(
            f"checkpoint {target.run_id} publication version is stale"
        )
    target.data = _json_safe_copy(candidate.data, field="checkpoint publication")
    target.version = candidate.version
    return target


async def _hydrate_messages(data: dict) -> list:
    history = data.get("messages") or data.get("history") or []
    ref = data.get("messages_ref")
    if not ref:
        return history
    try:
        raw = await object_storage.get(ref)
        payload = json.loads(raw)
        full = payload.get("messages") or payload.get("history") or []
        tail = history
        if tail and full and len(full) > len(tail):
            return full[: len(full) - len(tail)] + tail
        return full or history
    except Exception:
        log.exception("failed to load checkpoint messages from %s", ref)
        return history


async def _maybe_offload_messages(cp: Checkpoint, next_version: int) -> None:
    history = cp.data.get("messages") or cp.data.get("history") or []
    if len(history) <= settings.CHECKPOINT_S3_THRESHOLD_MESSAGES:
        cp.data.pop("messages_ref", None)
        return
    version_key = object_storage.checkpoint_key(
        cp.tenant_id, cp.run_id, next_version,
    )
    stem, suffix = version_key.rsplit(".", 1)
    key = f"{stem}-{uuid4().hex}.{suffix}"
    payload = json.dumps(
        {"messages": history}, ensure_ascii=False, allow_nan=False,
    ).encode()
    await object_storage.put(key, payload, mime="application/json")
    tail = history[-settings.CHECKPOINT_INLINE_TAIL_MESSAGES:]
    cp.data["messages_ref"] = key
    cp.data["messages"] = tail
    cp.data["history"] = tail


async def save_checkpoint(db: AsyncSession, cp: Checkpoint, *,
                          commit: bool = True) -> Checkpoint:
    if (cp.version is not None and
            (isinstance(cp.version, bool) or not isinstance(cp.version, int)
             or cp.version < 0)):
        raise ValueError("checkpoint version must be a non-negative integer or null")

    data = _json_safe_copy(cp.data, field="checkpoint")
    if "pending_tool_batch" in data:
        data["pending_tool_batch"] = normalize_pending_tool_batch(
            data["pending_tool_batch"]
        )
    if "completed_tool_batch_receipt" in data:
        data["completed_tool_batch_receipt"] = (
            normalize_completed_tool_batch_receipt(
                data["completed_tool_batch_receipt"]
            )
        )
    if data.get("pending_tool_batch") is not None and data.get(
            "completed_tool_batch_receipt") is not None:
        raise ValueError("checkpoint cannot contain pending and completed tool batches")
    _validate_checkpoint_batch_turn(data)

    next_version = (cp.version or 0) + 1
    candidate = Checkpoint(
        cp.run_id, cp.tenant_id, data, version=cp.version,
    )
    await _maybe_offload_messages(candidate, next_version)
    candidate.data["_schema"] = CHECKPOINT_SCHEMA_VERSION
    candidate.data["_saved_at"] = datetime.now(timezone.utc).isoformat()
    candidate.version = next_version
    values = {
        "tenant_id": cp.tenant_id,
        "state": candidate.data,
        "version": next_version,
        "current_agent": candidate.data.get("current_agent", "default"),
        "turn": candidate.data.get(
            "iteration", candidate.data.get("turn", 0),
        ),
        "history": candidate.data.get(
            "messages", candidate.data.get("history", []),
        ),
        # This column remains the legacy human-approval field only.
        "pending_tool_call": candidate.data.get("pending_approval"),
        "updated_at": utcnow_naive(),
    }

    if cp.version is None:
        try:
            async with db.begin_nested():
                await db.execute(insert(RunState).values(
                    run_id=cp.run_id, **values,
                ))
        except IntegrityError as exc:
            raise StaleCheckpoint(
                f"checkpoint {cp.run_id} was created concurrently"
            ) from exc
    else:
        result = await db.execute(
            update(RunState).where(
                RunState.run_id == cp.run_id,
                RunState.tenant_id == cp.tenant_id,
                RunState.version == cp.version,
            ).values(**values)
        )
        if result.rowcount != 1:
            raise StaleCheckpoint(
                f"checkpoint {cp.run_id} version {cp.version} is stale"
            )
    if commit:
        await db.commit()
        return publish_checkpoint(cp, candidate)
    return candidate


async def load_checkpoint(db: AsyncSession, run_id: str) -> Checkpoint | None:
    row = await db.scalar(
        select(RunState).where(RunState.run_id == run_id)
        .execution_options(populate_existing=True)
    )
    if not row:
        return None
    data = _json_safe_copy(row.state, field="checkpoint") if row.state else {
        "messages": row.history,
        "iteration": row.turn,
        "current_agent": row.current_agent,
        "pending_approval": row.pending_tool_call,
        "seq": 0,
        "usage_partial": {},
        "tool_results": {},
    }
    schema = _checkpoint_schema(data)
    if schema == 4:
        if "pending_tool_batch" in data:
            data["pending_tool_batch"] = normalize_pending_tool_batch(
                data["pending_tool_batch"]
            )
        if "completed_tool_batch_receipt" in data:
            data["completed_tool_batch_receipt"] = (
                normalize_completed_tool_batch_receipt(
                    data["completed_tool_batch_receipt"]
                )
            )
        if data.get("pending_tool_batch") is not None and data.get(
                "completed_tool_batch_receipt") is not None:
            raise ValueError(
                "checkpoint cannot contain pending and completed tool batches"
            )
        _validate_checkpoint_batch_turn(data)
    else:
        data.pop("pending_tool_batch", None)
        data.pop("completed_tool_batch_receipt", None)
    full_history = await _hydrate_messages(data)
    data["messages"] = full_history
    data["history"] = full_history
    return Checkpoint(run_id=run_id, tenant_id=str(row.tenant_id),
                      data=data, version=row.version or 0)


class StateService:
    @staticmethod
    async def load(db, tenant_id, run_id):
        return await db.scalar(select(RunState).where(
            RunState.run_id == run_id, RunState.tenant_id == tenant_id))

    @staticmethod
    async def checkpoint(db, tenant_id, run_id, *, current_agent, turn,
                         history, pending_tool_call=None, seq=0,
                         usage_partial=None, paused_from=None,
                         tool_results=None, pending_tool_batch=None,
                         completed_tool_batch_receipt=None, commit=True):
        normalized_batch = normalize_pending_tool_batch(pending_tool_batch)
        normalized_receipt = normalize_completed_tool_batch_receipt(
            completed_tool_batch_receipt
        )
        if normalized_batch is not None and normalized_receipt is not None:
            raise ValueError("checkpoint cannot contain pending and completed tool batches")
        cp = Checkpoint(run_id=run_id, tenant_id=tenant_id, data={
            "messages": history,
            "history": history,
            "current_agent": current_agent,
            "iteration": turn,
            "turn": turn,
            "seq": seq,
            "usage_partial": usage_partial or {},
            "pending_approval": pending_tool_call,
            "paused_from": paused_from,
            "tool_results": tool_results or {},
            "pending_tool_batch": normalized_batch,
            "completed_tool_batch_receipt": normalized_receipt,
        })
        existing = await load_checkpoint(db, run_id)
        if existing:
            cp.version = existing.version
        return await save_checkpoint(db, cp, commit=commit)

    @staticmethod
    async def clear(db, tenant_id, run_id):
        state = await StateService.load(db, tenant_id, run_id)
        if state:
            await db.delete(state)
