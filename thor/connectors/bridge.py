"""Bounded HTTP reads and restart-safe rolling observations in Thor storage."""
from __future__ import annotations

import hashlib
import inspect
import json
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select

from thor.control_plane.transport import make_secret_resolver
from thor.domain.connector_models import ConnectorCheckpoint, SignalObservation
from .contracts import DELIVER, OBSERVE, ObservationBatch, ObservationRequest, SignalScope, utc_naive
from .registry import ConnectorUnavailable, RegistryConnectorLoader

MAX_RESPONSE_BYTES = 1024 * 1024


class RegisteredSignalBridge:
    def __init__(self, *, registry_sessions=None, state_sessions=None,
                 http_transport=None, secret_resolver=None, page_size=500, max_pages=8):
        from thor.core.db import session_for
        from thor.core.db_bindings import AGENT_CONTROL, PLATFORM
        if type(page_size) is not int or not 1 <= page_size <= 500:
            raise ValueError("page_size must be 1..500")
        if type(max_pages) is not int or not 1 <= max_pages <= 100:
            raise ValueError("max_pages must be 1..100")
        self.loader = RegistryConnectorLoader(registry_sessions or (lambda: session_for(AGENT_CONTROL)))
        self.state_sessions = state_sessions or (lambda: session_for(PLATFORM))
        self.http_transport = http_transport
        self.secret_resolver = secret_resolver or make_secret_resolver()
        self.page_size = page_size
        self.max_pages = max_pages

    async def registered_scopes(self, *, env=None):
        return await self.loader.scopes(env=env)

    async def _http(self, registered, operation, payload, *, idempotency_key=None):
        try:
            secret = self.secret_resolver.resolve(registered.context.connector.secret_ref)
            if inspect.isawaitable(secret):
                secret = await secret
            from thor.core.config import settings
            if (not isinstance(secret, str) or not 32 <= len(secret) <= 512
                    or any(ord(c) <= 32 for c in secret) or len(secret.split(".")) == 3
                    or secret == settings.INTERNAL_TOKEN):
                raise ConnectorUnavailable("dedicated connector service secret is invalid")
            scope = registered.scope
            headers = {"X-Connector-Token": secret, "X-Connector-Id": registered.connector_id,
                       "X-Tenant-Id": scope.tenant_id, "X-Environment": scope.env,
                       "X-Application-Id": scope.application_id, "X-Connector-Schema": "1"}
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key
            path = "signals/observations/v1" if operation == OBSERVE else "decision-settled"
            timeout = min(registered.context.capability.timeout_ms, 30_000) / 1000
            async with httpx.AsyncClient(transport=self.http_transport, timeout=timeout,
                                         follow_redirects=False, trust_env=False) as client:
                async with client.stream("POST", f"{registered.endpoint}/{path}",
                                         json=payload, headers=headers) as response:
                    if response.status_code != 200:
                        raise ConnectorUnavailable("connector owner rejected request")
                    length = response.headers.get("content-length")
                    if length is not None and int(length) > MAX_RESPONSE_BYTES:
                        raise ConnectorUnavailable("connector owner response exceeds limit")
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(chunks) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise ConnectorUnavailable("connector owner response exceeds limit")
                        chunks.extend(chunk)
                    return bytes(chunks)
        except ConnectorUnavailable:
            raise
        except Exception:
            # Credential, URL and remote body/error text never leave this boundary.
            raise ConnectorUnavailable("connector owner HTTP unavailable") from None

    @staticmethod
    def _where(model, registered):
        return (model.tenant_id == registered.scope.tenant_id,
                model.env == registered.scope.env,
                model.application_id == registered.scope.application_id,
                model.source_id == registered.source_id)

    async def _cursor(self, registered):
        async with self.state_sessions() as db:
            row = await db.scalar(select(ConnectorCheckpoint).where(*self._where(ConnectorCheckpoint, registered)))
            if row is None:
                return None, ""
            if row.owner_fingerprint != registered.owner_fingerprint or row.schema_version != 1:
                raise ConnectorUnavailable("connector source identity changed; explicit replay required")
            return row.published_at, row.event_id

    async def _checkpoint(self, registered, request, batch):
        async with self.state_sessions() as db:
            # Owner context SQL (RLS on PostgreSQL) may have already begun the
            # outer transaction. A savepoint also rolls back a rejected page.
            async with db.begin_nested():
                row = await db.scalar(select(ConnectorCheckpoint).where(
                    *self._where(ConnectorCheckpoint, registered)).with_for_update())
                previous = (utc_naive(request.after_published_at) if request.after_published_at else None, request.after_id)
                if row is not None and ((row.published_at, row.event_id) != previous
                                        or row.owner_fingerprint != registered.owner_fingerprint):
                    raise ConnectorUnavailable("connector checkpoint advanced concurrently")
                if row is None:
                    row = ConnectorCheckpoint(**registered.scope.model_dump(), source_id=registered.source_id,
                        connector_id=registered.connector_id, owner_fingerprint=registered.owner_fingerprint)
                    db.add(row)
                inserted = 0
                for item in batch.events:
                    identity = {"type": item.event_type, "occurred_at": utc_naive(item.occurred_at).isoformat(),
                                "payload": item.payload}
                    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                                      allow_nan=False).encode()).hexdigest()
                    known = await db.scalar(select(SignalObservation).where(
                        *self._where(SignalObservation, registered), SignalObservation.source_event_id == item.id))
                    if known is not None:
                        if known.content_hash != digest:
                            raise ConnectorUnavailable("source event ID reused with different content")
                        continue
                    db.add(SignalObservation(**registered.scope.model_dump(), source_id=registered.source_id,
                        source_event_id=item.id, event_type=item.event_type, schema_version=1,
                        payload=item.payload, content_hash=digest, occurred_at=utc_naive(item.occurred_at),
                        published_at=utc_naive(item.published_at)))
                    inserted += 1
                row.published_at = utc_naive(batch.next_published_at) if batch.next_published_at else None
                row.event_id = batch.next_id
                row.caught_up_at = None if batch.has_more else utc_naive(batch.observed_at)
            await db.commit()
            return inserted

    async def _poll(self, scope):
        inserted = 0
        for _ in range(self.max_pages):
            # Every page resolves live application/binding/source/connector/policy.
            registered = await self.loader.resolve(scope, OBSERVE, payload=scope.model_dump())
            cursor_at, cursor_id = await self._cursor(registered)
            request = ObservationRequest(schema_version=1, **scope.model_dump(), source_id=registered.source_id,
                after_published_at=cursor_at.replace(tzinfo=timezone.utc) if cursor_at else None,
                after_id=cursor_id, limit=self.page_size)
            raw = await self._http(registered, OBSERVE, request.model_dump(mode="json"))
            batch = ObservationBatch.model_validate_json(raw)
            batch.validate_request(request)
            inserted += await self._checkpoint(registered, request, batch)
            if not batch.has_more:
                return registered, inserted
        raise ConnectorUnavailable("connector replay is still catching up")

    async def poll(self, *, tenant_id, env, application_id):
        try:
            _, inserted = await self._poll(SignalScope(tenant_id=tenant_id, env=env, application_id=application_id))
            return inserted
        except ConnectorUnavailable:
            raise
        except Exception:
            raise ConnectorUnavailable("connector observation checkpoint unavailable") from None

    async def signals(self, *, tenant_id, env, application_id, now=None):
        try:
            scope = SignalScope(tenant_id=tenant_id, env=env, application_id=application_id)
            registered, _ = await self._poll(scope)
            now = utc_naive(now or datetime.now(timezone.utc))
            async with self.state_sessions() as db:
                checkpoint = await db.scalar(select(ConnectorCheckpoint).where(*self._where(ConnectorCheckpoint, registered)))
                if (checkpoint is None or checkpoint.caught_up_at is None
                        or checkpoint.caught_up_at < now - timedelta(minutes=2)):
                    raise ConnectorUnavailable("connector observation watermark is stale")
                rows = (await db.scalars(select(SignalObservation).where(
                    *self._where(SignalObservation, registered), SignalObservation.occurred_at >= now - timedelta(days=7),
                    SignalObservation.occurred_at <= now).order_by(
                        SignalObservation.occurred_at, SignalObservation.published_at, SignalObservation.source_event_id))).all()
            latest = {}
            cancelled = changed = 0
            for item in rows:
                if item.event_type == "order.refunded":
                    latest[item.payload["order_id"]] = item.payload["refunded_cents"]
                elif item.occurred_at >= now - timedelta(days=1):
                    cancelled += item.event_type == "order.cancelled"
                    changed += item.event_type == "price.changed"
            return {"commerce.order.refunded_cents": float(sum(latest.values())),
                    "commerce.order.cancel_count": float(cancelled), "commerce.pricing.change_count": float(changed)}
        except ConnectorUnavailable:
            raise
        except Exception:
            raise ConnectorUnavailable("connector rolling observation unavailable") from None

    async def deliver_outcome(self, *, tenant_id, env, application_id, decision_id, idempotency_key, payload):
        try:
            scope = SignalScope(tenant_id=tenant_id, env=env, application_id=application_id)
            if (not isinstance(payload, dict) or payload.get("tenant_id") != tenant_id
                    or payload.get("env") != env or payload.get("decision_id") != decision_id
                    or idempotency_key != f"decision.settled:{decision_id}:{payload.get('window', '')}"):
                raise ConnectorUnavailable("outcome DTO scope or idempotency mismatch")
            body = {"tenant_id": tenant_id, "decision_id": decision_id,
                    "idempotency_key": idempotency_key, "payload": payload}
            registered = await self.loader.resolve(scope, DELIVER, payload=body, idempotency_key=idempotency_key)
            raw = await self._http(registered, DELIVER, body, idempotency_key=idempotency_key)
            result = json.loads(raw)
            if (not isinstance(result, dict) or set(result) != {"enqueued", "event_id"}
                    or result["enqueued"] is not True or not isinstance(result["event_id"], str)
                    or not 1 <= len(result["event_id"]) <= 36
                    or any(ord(c) <= 32 for c in result["event_id"])):
                raise ConnectorUnavailable("outcome owner did not acknowledge DTO")
            return True
        except ConnectorUnavailable:
            raise
        except Exception:
            raise ConnectorUnavailable("outcome connector unavailable") from None


_bridge = None


def get_signal_bridge():
    global _bridge
    if _bridge is None:
        _bridge = RegisteredSignalBridge()
    return _bridge


class RegisteredOutcomeEventClient:
    application_scoped = True

    async def enqueue_decision_settled(self, **kwargs):
        return await get_signal_bridge().deliver_outcome(**kwargs)
