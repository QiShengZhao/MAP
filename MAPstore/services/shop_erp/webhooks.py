"""批次 D · D4 Webhook 订阅、签名、重试与死信。

复用既有 outbox 可靠发布（events.enqueue_event）做上游，不另造消息系统。
本模块负责下游投递：订阅 CRUD、HMAC-SHA256 签名、指数退避重试、死信终态。
"""
import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import socket
from datetime import datetime, timedelta
from urllib.parse import SplitResult, urlsplit

import httpx
import httpcore
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, or_, select

from MAPstore.core.config import settings
from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.backend.domain.d4_openapi_models import (WebhookDelivery,
                                          WebhookSubscription)
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.core.secret_box import (SecretBox, SecretBoxError,
                                      require_secret_box)
from MAPstore.services.shop_erp.audit import record_audit


router = APIRouter(prefix="/v1/erp/webhooks", tags=["shop-erp-webhooks"])
get_db_erp = get_db_for(ERP)
_erp_admin = require_role("owner", "admin")

MAX_ATTEMPTS = 5
DNS_RESOLUTION_TIMEOUT = 5.0
SIGNATURE_HEADER = "X-Map-Signature"
EVENT_ID_HEADER = "X-Map-Event-Id"
log = logging.getLogger("shop_erp.webhooks")
_NON_PUBLIC_NETWORKS = (
    # IANA special-purpose ranges that Python's ``is_global`` has treated as
    # globally routable on some supported Python versions (notably
    # 192.0.0.9/32 and 192.0.0.10/32).
    ipaddress.ip_network("192.0.0.0/24"),
)


class WebhookURLValidationError(ValueError):
    """订阅地址不符合 webhook 出站安全策略。"""


class WebhookSSRFError(ValueError):
    """订阅地址解析到了不允许出站的网络地址。"""


class WebhookDNSResolutionError(OSError):
    """订阅地址无法可靠解析；不能在未验证目标的情况下发送。"""


def _allow_local_http() -> bool:
    """Return the explicit opt-in for HTTP test endpoints.

    Production never accepts HTTP.  The setting is deliberately read both
    from ``Settings`` and the process environment so a test can opt in without
    requiring a settings-model change in an independently deployed service.
    """
    configured = getattr(settings, "WEBHOOK_ALLOW_LOCAL_HTTP", None)
    env_override = (os.getenv("WEBHOOK_ALLOW_LOCAL_HTTP") or
                    os.getenv("ERP_WEBHOOK_ALLOW_LOCAL_HTTP") or "")
    if env_override:
        configured = env_override
    if isinstance(configured, str):
        configured = configured.strip().lower() in {"1", "true", "yes", "on"}
    return bool(configured) and str(getattr(settings, "ENV", "production")) \
        .lower() in {"test", "testing", "dev", "development"}


def _url_parts(url: str) -> tuple[str, SplitResult]:
    if not isinstance(url, str):
        raise WebhookURLValidationError("webhook url must be a string")
    value = url.strip()
    if not value or any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7f
                        for char in value):
        raise WebhookURLValidationError("webhook url contains invalid characters")
    try:
        parts = urlsplit(value)
        # Accessing hostname/port forces urllib to reject malformed brackets
        # and ports instead of allowing httpx to interpret them differently.
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise WebhookURLValidationError("invalid webhook url") from exc
    if not host or not parts.netloc:
        raise WebhookURLValidationError("webhook url must include a host")
    if port == 0:
        raise WebhookURLValidationError("webhook url port must be non-zero")
    if "@" in parts.netloc or parts.username is not None \
            or parts.password is not None:
        raise WebhookURLValidationError("webhook url must not include userinfo")
    if "#" in value or parts.fragment:
        raise WebhookURLValidationError("webhook url must not include a fragment")
    if "%" in host:
        # IPv6 zone identifiers can select a link-local interface and are not
        # meaningful for a public merchant endpoint.
        raise WebhookURLValidationError("webhook url host must not include a zone")
    try:
        host_ascii = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise WebhookURLValidationError("invalid webhook url host") from exc
    if not host_ascii or any(char in host_ascii for char in " /\\\t\r\n"):
        raise WebhookURLValidationError("invalid webhook url host")
    return value, parts


def validate_webhook_url(url: str) -> str:
    """Validate and normalize a merchant webhook endpoint.

    HTTPS is mandatory.  HTTP is available only for an explicitly enabled
    non-production test/development process and only for local hostnames.  URL
    credentials and fragments are forbidden because they are ambiguous in
    logs, clients, and signature verification.
    """
    value, parts = _url_parts(url)
    scheme = parts.scheme.lower()
    if scheme == "https":
        return value
    if scheme != "http":
        raise WebhookURLValidationError(
            "webhook url scheme must be https (http is test-only)")
    host = (parts.hostname or "").lower().rstrip(".")
    local_names = {"localhost", "localhost.localdomain", "127.0.0.1", "::1"}
    if not (_allow_local_http() and host in local_names):
        raise WebhookURLValidationError(
            "http webhook urls are allowed only for explicitly enabled local tests")
    return value


def _ip_is_public(address: str) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    # ``is_global`` is intentionally combined with the explicit categories:
    # it also excludes documentation/test ranges and carrier-grade NAT, which
    # are not safe destinations for a server-side webhook worker.
    mapped = getattr(parsed, "ipv4_mapped", None)
    if mapped is not None:
        parsed = mapped
    if any(parsed in network for network in _NON_PUBLIC_NETWORKS):
        return False
    return (parsed.is_global and not parsed.is_loopback
            and not parsed.is_private and not parsed.is_link_local
            and not parsed.is_multicast and not parsed.is_reserved
            and not parsed.is_unspecified)


def _network_target_allowed(address: str, *, allow_loopback: bool = False) -> bool:
    if _ip_is_public(address):
        return True
    if not allow_loopback:
        return False
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    parsed = getattr(parsed, "ipv4_mapped", None) or parsed
    return parsed.is_loopback


async def resolve_webhook_addresses(url: str) -> tuple[str, ...]:
    """Resolve *url* and return only verified public IP targets.

    Resolution happens for every delivery.  A hostname that returns even one
    forbidden address is rejected as a whole, rather than picking a random
    public answer and leaving a DNS-rebinding/round-robin escape hatch.
    """
    value = validate_webhook_url(url)
    _, parts = _url_parts(value)
    host = parts.hostname
    assert host is not None  # guarded by _url_parts
    host = host.encode("idna").decode("ascii").rstrip(".")
    port = parts.port if parts.port is not None else (
        443 if parts.scheme.lower() == "https" else 80)
    allow_loopback = (parts.scheme.lower() == "http" and _allow_local_http()
                      and host.lower() in {
                          "localhost", "localhost.localdomain", "127.0.0.1", "::1"})
    try:
        infos = await asyncio.wait_for(asyncio.to_thread(
            socket.getaddrinfo, host, port, socket.AF_UNSPEC,
            socket.SOCK_STREAM), timeout=DNS_RESOLUTION_TIMEOUT)
    except (OSError, UnicodeError, asyncio.TimeoutError) as exc:
        raise WebhookDNSResolutionError(
            "webhook hostname could not be resolved") from exc
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            raise WebhookDNSResolutionError("webhook resolver returned no address")
        address = sockaddr[0]
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError as exc:
            raise WebhookDNSResolutionError(
                "webhook resolver returned an invalid address") from exc
        canonical = str(getattr(parsed, "ipv4_mapped", None) or parsed)
        if not _network_target_allowed(
                canonical, allow_loopback=allow_loopback):
            raise WebhookSSRFError(
                f"webhook target resolves to a forbidden address ({canonical})")
        if canonical not in addresses:
            addresses.append(canonical)
    if not addresses:
        raise WebhookDNSResolutionError("webhook hostname resolved to no addresses")
    return tuple(addresses)


class _PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """httpcore backend that connects only to pre-validated IP addresses.

    The request URL remains on the original hostname, preserving HTTPS SNI and
    certificate verification, while TCP never performs a second DNS lookup.
    """

    def __init__(self, addresses: tuple[str, ...], *, allow_loopback: bool = False):
        self._addresses = addresses
        self._allow_loopback = allow_loopback
        self._backend = httpcore.AnyIOBackend()

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                          local_address: str | None = None,
                          socket_options=None):
        last_error: Exception | None = None
        for address in self._addresses:
            if not _network_target_allowed(
                    address, allow_loopback=self._allow_loopback):
                raise WebhookSSRFError(
                    f"webhook connection target is no longer public ({address})")
            try:
                stream = await self._backend.connect_tcp(
                    address, port, timeout=timeout, local_address=local_address,
                    socket_options=socket_options)
                peer = stream.get_extra_info("server_addr")
                if peer:
                    peer_address = str(peer[0])
                    if not _network_target_allowed(
                            peer_address, allow_loopback=self._allow_loopback):
                        await stream.aclose()
                        raise WebhookSSRFError(
                            f"webhook connected to forbidden address ({peer_address})")
                return stream
            except WebhookSSRFError:
                raise
            except Exception as exc:  # noqa: BLE001 - try every verified answer
                last_error = exc
        if last_error is not None:
            raise last_error
        raise WebhookDNSResolutionError("webhook has no verified connection target")

    async def connect_unix_socket(self, *args, **kwargs):
        raise WebhookSSRFError("unix socket webhook targets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def _pinned_transport(addresses: tuple[str, ...], *,
                      allow_loopback: bool = False) -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport(
        verify=True, trust_env=False, retries=0)
    pool = getattr(transport, "_pool", None)
    if pool is None or not hasattr(pool, "_network_backend"):
        # This is a deliberate fail-closed compatibility check.  A future
        # httpx/httpcore API must not silently re-enable hostname resolution.
        raise RuntimeError("httpx transport cannot enforce webhook DNS pinning")
    pool._network_backend = _PinnedNetworkBackend(
        addresses, allow_loopback=allow_loopback)
    return transport


def _canonical_json(payload: dict) -> bytes:
    """The exact compact JSON representation sent and signed downstream."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True, allow_nan=False).encode("utf-8")


def _delivery_event_id(event_id: str, subscription_id: str) -> str:
    raw = f"{event_id}:{subscription_id}"
    # The schema predates UUID-sized composite IDs (36 + 1 + 36 > 64). Keep
    # the readable form for existing/small IDs and hash only oversized keys.
    return raw if len(raw) <= 64 else hashlib.sha256(raw.encode()).hexdigest()


def _delivery_event_id_candidates(
        event_id: str, subscription_id: str) -> tuple[str, ...]:
    """Return current and legacy keys while the delivery schema is upgraded."""
    current = _delivery_event_id(event_id, subscription_id)
    raw = f"{event_id}:{subscription_id}"
    return (current,) if current == raw else (current, raw)


class SubscriptionIn(BaseModel):
    url: str = Field(min_length=1, max_length=512)
    events: list[str] = Field(default_factory=list)
    secret: str = Field(default="", max_length=256)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return validate_webhook_url(value)


class SubscriptionUpdateIn(BaseModel):
    url: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    events: list[str] | None = None
    secret: str | None = None

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str | None) -> str | None:
        return validate_webhook_url(value) if value is not None else None


# ------------------------------------------------------------- 签名（纯函数）

def sign_payload(secret: str, body: bytes) -> str:
    """HMAC-SHA256 十六进制签名；无 secret 时返回空串。"""
    if not secret:
        return ""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes, signature: str) -> bool:
    if not secret and not signature:
        return True
    if not secret or not signature:
        return False
    return hmac.compare_digest(sign_payload(secret, body), signature)


def _encrypt_secret(secret: str) -> str:
    if not secret:
        return ""
    box = require_secret_box()   # 主密钥缺失 = 拒绝存储，不落明文
    return box.encrypt(secret)


def _decrypt_secret(subscription: WebhookSubscription) -> str:
    if not subscription.secret_ciphertext:
        return ""
    box: SecretBox = require_secret_box()
    return box.decrypt(subscription.secret_ciphertext)


def _next_retry(attempts: int) -> datetime:
    return datetime.utcnow() + timedelta(seconds=min(2 ** attempts, 300))


async def dispatch_outbox_webhooks(db, *, limit: int = 100) -> int:
    """投递已发布 outbox 事件到匹配的商户订阅。

    Delivery rows are the durable cursor.  We first handle rows whose retry
    time is due, then walk published events in a deterministic order while
    skipping already-successful, dead, not-yet-due, and non-matching work.
    Consequently an old successful/non-matching event cannot consume the
    batch window forever and starve newer events.
    """
    from MAPstore.backend.domain.erp_models import ErpOutboxEvent

    if limit <= 0:
        return 0
    now = datetime.utcnow()
    delivered = 0

    # Retry durable delivery state first.  ``pending`` is used by the manual
    # retry endpoint; failed rows are eligible only once their backoff expires.
    due_rows = (await db.scalars(select(WebhookDelivery).join(
        WebhookSubscription,
        (WebhookSubscription.id == WebhookDelivery.subscription_id)
        & (WebhookSubscription.tenant_id == WebhookDelivery.tenant_id)).where(
        WebhookSubscription.enabled.is_(True),
        WebhookDelivery.status.in_(["pending", "failed"]),
        (WebhookDelivery.next_retry_at.is_(None)
         | (WebhookDelivery.next_retry_at <= now)))
        .order_by(WebhookDelivery.created_at, WebhookDelivery.id)
        .limit(limit).with_for_update(skip_locked=True))).all()
    for delivery in due_rows:
        if delivered >= limit:
            break
        subscription = await db.scalar(select(WebhookSubscription).where(
            WebhookSubscription.id == delivery.subscription_id,
            WebhookSubscription.tenant_id == delivery.tenant_id))
        if subscription is None or not subscription.enabled:
            continue
        status = await deliver_webhook(
            db, subscription=subscription, event_type=delivery.event_type,
            event_id=delivery.event_id, payload=delivery.payload or {})
        delivery.status = status
        delivered += 1

    subscriptions = (await db.scalars(select(WebhookSubscription).where(
        WebhookSubscription.enabled.is_(True))
        .order_by(WebhookSubscription.tenant_id,
                  WebhookSubscription.created_at,
                  WebhookSubscription.id))).all()
    subscriptions_by_tenant: dict[str, list[WebhookSubscription]] = {}
    for subscription in subscriptions:
        subscriptions_by_tenant.setdefault(subscription.tenant_id, []).append(
            subscription)

    # Walk published events in bounded keyset pages.  The page is deliberately
    # at least 100 rows even for a small dispatch limit: a long prefix of
    # successful/non-matching events is scanned cheaply, while the number of
    # actual network attempts remains capped by ``limit``.
    page_size = max(limit, 100)
    cursor: tuple[datetime, str] | None = None
    while delivered < limit:
        stmt = select(ErpOutboxEvent).where(
            ErpOutboxEvent.status == "published")
        if cursor is not None:
            cursor_created, cursor_id = cursor
            stmt = stmt.where(or_(
                ErpOutboxEvent.created_at > cursor_created,
                and_(ErpOutboxEvent.created_at == cursor_created,
                     ErpOutboxEvent.id > cursor_id)))
        events = (await db.scalars(stmt.order_by(
            ErpOutboxEvent.created_at, ErpOutboxEvent.id).limit(page_size)
            .with_for_update(skip_locked=True))).all()
        if not events:
            break
        cursor = (events[-1].created_at, events[-1].id)

        candidate_ids = [
            delivery_id
            for event in events
            for subscription in subscriptions_by_tenant.get(
                event.tenant_id, [])
            for delivery_id in _delivery_event_id_candidates(
                event.id, subscription.id)
        ]
        deliveries_by_event = {}
        if candidate_ids:
            rows: list[WebhookDelivery] = []
            # Keep the IN list below SQLite's variable limit as well as the
            # much larger production PostgreSQL limit.
            for offset in range(0, len(candidate_ids), 500):
                rows.extend((await db.scalars(select(WebhookDelivery).where(
                    WebhookDelivery.event_id.in_(candidate_ids[offset:offset + 500])
                ))).all())
            deliveries_by_event = {
                (row.tenant_id, row.event_id): row for row in rows}

        for event in events:
            if delivered >= limit:
                break
            for subscription in subscriptions_by_tenant.get(event.tenant_id, []):
                events_filter = set(subscription.events or [])
                if events_filter and event.event_type not in events_filter:
                    continue
                delivery_id = _delivery_event_id(event.id, subscription.id)
                existing = next(
                    (deliveries_by_event.get((event.tenant_id, candidate))
                     for candidate in _delivery_event_id_candidates(
                         event.id, subscription.id)
                     if deliveries_by_event.get((event.tenant_id, candidate))
                     is not None), None)
                if existing is not None:
                    if existing.status in {"success", "dead"}:
                        continue
                    if (existing.next_retry_at is not None
                            and existing.next_retry_at > now):
                        continue
                if existing is None:
                    # Reserve the durable cursor before invoking the transport.
                    # Besides making concurrent workers observe the same logical
                    # delivery, this keeps the dispatch contract intact for
                    # instrumented/test transports that return a status without
                    # creating the ORM row themselves.
                    existing = WebhookDelivery(
                        tenant_id=event.tenant_id,
                        subscription_id=subscription.id,
                        event_type=event.event_type,
                        event_id=delivery_id,
                        payload=event.payload or {})
                    db.add(existing)
                    await db.flush()
                    deliveries_by_event[(event.tenant_id, delivery_id)] = existing
                status = await deliver_webhook(
                    db, subscription=subscription, event_type=event.event_type,
                    event_id=delivery_id,
                    payload=event.payload or {})
                existing.status = status
                delivered += 1
    if delivered:
        await db.commit()
    return delivered


async def webhook_dispatch_loop(interval: float = 15.0) -> None:
    """后台轮询 outbox；投递失败不终止后续轮询。"""
    from MAPstore.core.database import session_for
    from MAPstore.core.db_bindings import ERP

    while True:
        try:
            async with session_for(ERP) as db:
                await dispatch_outbox_webhooks(db)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("webhook dispatcher iteration failed")
        await asyncio.sleep(interval)


def _public(subscription: WebhookSubscription) -> dict:
    return {
        "id": subscription.id,
        "url": subscription.url,
        "events": subscription.events,
        "enabled": subscription.enabled,
        "created_at": subscription.created_at.isoformat(),
        "updated_at": subscription.updated_at.isoformat(),
    }


async def create_subscription(db, *, tenant_id: str, url: str,
                              events: list[str], secret: str = "",
                              ) -> WebhookSubscription:
    url = validate_webhook_url(url)
    row = WebhookSubscription(
        tenant_id=tenant_id, url=url, events=events,
        secret_ciphertext=_encrypt_secret(secret))
    db.add(row)
    await db.flush()
    return row


async def deliver_webhook(db, *, subscription: WebhookSubscription,
                          event_type: str, event_id: str, payload: dict,
                          client: httpx.AsyncClient | None = None) -> str:
    """投递一次并记录结果；返回新状态（success / failed / dead）。

    幂等：同一 ``event_id`` 已成功则不再投递。重试由调用方按
    ``next_retry_at`` 重新调度，本函数只负责单次投递与状态推进。
    """
    existing = await db.scalar(select(WebhookDelivery).where(
        WebhookDelivery.tenant_id == subscription.tenant_id,
        WebhookDelivery.event_id == event_id))
    if existing is not None and existing.status in {"success", "dead"}:
        return existing.status
    delivery = existing or WebhookDelivery(
        tenant_id=subscription.tenant_id,
        subscription_id=subscription.id, event_type=event_type,
        event_id=event_id, payload=payload)

    body = _canonical_json(payload)
    try:
        addresses = await resolve_webhook_addresses(subscription.url)
    except WebhookSSRFError as exc:
        # A forbidden destination is permanent until the merchant changes the
        # subscription; retrying it would only create an SSRF probe loop.
        ok = False
        error = f"SSRF blocked: {exc}"
        permanent_failure = True
        addresses = ()
    except WebhookDNSResolutionError as exc:
        # DNS outages can recover, but no request is sent without a verified
        # answer.  The normal backoff path will retry later.
        ok = False
        error = f"DNS resolution failed: {exc}"
        permanent_failure = False
        addresses = ()
    except WebhookURLValidationError as exc:
        ok = False
        error = f"invalid webhook URL: {exc}"
        permanent_failure = True
        addresses = ()
    else:
        signature = sign_payload(_decrypt_secret(subscription), body)
        headers = {SIGNATURE_HEADER: signature, EVENT_ID_HEADER: event_id,
                   "Content-Type": "application/json"}
        owns_client = client is None
        active_client = client
        try:
            if owns_client:
                # Pin TCP to the just-validated addresses and disable proxy and
                # redirect behavior.  A redirect is a fresh URL and therefore
                # must never escape the SSRF validation above.
                active_client = httpx.AsyncClient(
                    timeout=10, follow_redirects=False, trust_env=False,
                    transport=_pinned_transport(
                        addresses,
                        allow_loopback=(urlsplit(subscription.url).scheme == "http"
                                        and _allow_local_http())))
            assert active_client is not None
            resp = await active_client.post(
                subscription.url, content=body, headers=headers,
                follow_redirects=False)
            ok = resp.status_code < 300
            error = "" if ok else f"HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001 - delivery must advance state
            ok = False
            error = f"{type(exc).__name__}: {exc}"
        finally:
            if owns_client and active_client is not None:
                try:
                    await active_client.aclose()
                except Exception:  # noqa: BLE001 - close must not lose outcome
                    log.debug("failed to close webhook http client", exc_info=True)
        permanent_failure = False

    delivery.attempts = int(delivery.attempts or 0) + 1
    if ok:
        delivery.status = "success"
        delivery.last_error = ""
        delivery.next_retry_at = None
    elif permanent_failure or delivery.attempts >= MAX_ATTEMPTS:
        delivery.status = "dead"
        delivery.last_error = error
        delivery.next_retry_at = None
    else:
        delivery.status = "failed"
        delivery.last_error = error
        delivery.next_retry_at = _next_retry(delivery.attempts)
    if existing is None:
        db.add(delivery)
    await db.flush()
    return delivery.status


@router.get("")
async def list_subscriptions(auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    rows = (await db.scalars(select(WebhookSubscription).where(
        WebhookSubscription.tenant_id == auth.tenant_id)
        .order_by(WebhookSubscription.created_at.desc()).limit(200))).all()
    return {"subscriptions": [_public(r) for r in rows]}


@router.post("")
async def create_subscription_api(req: SubscriptionIn,
                                  auth: AuthContext = Depends(_erp_admin),
                                  db=Depends(get_db_erp)):
    try:
        row = await create_subscription(
            db, tenant_id=auth.tenant_id, url=req.url.strip(),
            events=req.events, secret=req.secret)
    except WebhookURLValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except SecretBoxError as exc:
        raise HTTPException(503, str(exc)) from exc
    record_audit(db, auth, action="webhook_subscription.created",
                 entity_type="webhook_subscriptions", entity_id=row.id,
                 after=_public(row))
    await db.commit()
    return _public(row)


@router.patch("/{subscription_id}")
async def update_subscription_api(subscription_id: str,
                                  req: SubscriptionUpdateIn,
                                  auth: AuthContext = Depends(_erp_admin),
                                  db=Depends(get_db_erp)):
    row = await db.scalar(select(WebhookSubscription).where(
        WebhookSubscription.id == subscription_id,
        WebhookSubscription.tenant_id == auth.tenant_id))
    if row is None:
        raise HTTPException(404, "subscription not found")
    before = _public(row)
    if req.url is not None:
        try:
            row.url = validate_webhook_url(req.url)
        except WebhookURLValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
    if req.enabled is not None:
        row.enabled = req.enabled
    if req.events is not None:
        row.events = req.events
    if req.secret is not None:
        try:
            row.secret_ciphertext = _encrypt_secret(req.secret)
        except SecretBoxError as exc:
            raise HTTPException(503, str(exc)) from exc
    record_audit(db, auth, action="webhook_subscription.updated",
                 entity_type="webhook_subscriptions", entity_id=row.id,
                 before=before, after=_public(row))
    await db.commit()
    return _public(row)


@router.delete("/{subscription_id}")
async def delete_subscription_api(subscription_id: str,
                                  auth: AuthContext = Depends(_erp_admin),
                                  db=Depends(get_db_erp)):
    row = await db.scalar(select(WebhookSubscription).where(
        WebhookSubscription.id == subscription_id,
        WebhookSubscription.tenant_id == auth.tenant_id))
    if row is None:
        raise HTTPException(404, "subscription not found")
    await db.delete(row)
    record_audit(db, auth, action="webhook_subscription.deleted",
                 entity_type="webhook_subscriptions", entity_id=subscription_id)
    await db.commit()
    return {"ok": True}


@router.get("/deliveries")
async def list_deliveries(auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    rows = (await db.scalars(select(WebhookDelivery).where(
        WebhookDelivery.tenant_id == auth.tenant_id)
        .order_by(WebhookDelivery.created_at.desc()).limit(500))).all()
    return {"deliveries": [{
        "id": r.id, "subscription_id": r.subscription_id,
        "event_type": r.event_type, "event_id": r.event_id,
        "status": r.status, "attempts": r.attempts,
        "last_error": r.last_error,
        "next_retry_at": r.next_retry_at.isoformat()
        if r.next_retry_at else None,
        "created_at": r.created_at.isoformat(),
    } for r in rows]}


@router.post("/deliveries/{delivery_id}/retry")
async def retry_delivery(delivery_id: str,
                         auth: AuthContext = Depends(_erp_admin),
                         db=Depends(get_db_erp)):
    row = await db.scalar(select(WebhookDelivery).where(
        WebhookDelivery.id == delivery_id,
        WebhookDelivery.tenant_id == auth.tenant_id))
    if row is None:
        raise HTTPException(404, "delivery not found")
    old_status = row.status
    old_attempts = row.attempts
    row.status = "pending"
    row.attempts = 0
    row.next_retry_at = None
    record_audit(db, auth, action="webhook_delivery.retried",
                 entity_type="webhook_deliveries", entity_id=row.id,
                 before={"status": old_status, "attempts": old_attempts},
                 after={"status": "pending", "attempts": 0})
    await db.commit()
    return {"ok": True, "status": row.status}
