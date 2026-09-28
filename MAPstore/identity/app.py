"""Standalone Commerce identity API; intentionally not wired to the default gateway."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import inspect
import logging
import re
import secrets
import uuid

import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from MAPstore.core.redis_client import get_redis
from MAPstore.core.config import settings
from MAPstore.core.mailer import (MailDeliveryError, MailNotConfigured,
                                  send_email, smtp_configuration_status)
from MAPstore.identity import models
from MAPstore.identity.database import (create_identity_engine,
                                        create_identity_session_factory,
                                        require_identity_audit_runtime_privileges)
from MAPstore.identity.passwords import hash_password, verify_password
from MAPstore.identity.tokens import CommerceTokenConfigError
from MAPstore.identity.tokens import (ACCESS_TTL_SECONDS, issue_access,
                                      validate_signing_configuration,
                                      verify_access)


log = logging.getLogger("commerce.identity")
router_prefix = "/v1/auth"
REFRESH_TTL = timedelta(days=30)
LOGIN_LOCKOUT_SECONDS = 900
LOGIN_FAILURE_LIMIT = 5
EMAIL_CODE_ATTEMPT_LIMIT = 5
EMAIL_CODE_RATE_LIMIT = 3
bearer = HTTPBearer(auto_error=False)
_DUMMY_PASSWORD_HASH = hash_password("commerce-identity-dummy-password")


class RegisterIn(BaseModel):
    email: EmailStr
    password: str
    tenant_name: str | None = None
    display_name: str = ""
    code: str | None = Field(default=None, min_length=6, max_length=6,
                             pattern=r"^[0-9]{6}$")

    @field_validator("password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        if (len(value) < 10 or value.isalnum()
                or not any(char.isupper() for char in value)
                or not any(char.isdigit() for char in value)):
            raise ValueError("password must be >=10 chars with upper/digit/symbol")
        return value

    @field_validator("tenant_name")
    @classmethod
    def valid_tenant_name(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not 2 <= len(value) <= 64:
            raise ValueError("tenant_name length 2~64")
        return value


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    tenant_id: str | None = None


class EmailCodeIn(BaseModel):
    email: EmailStr


class LoginCodeIn(BaseModel):
    email: EmailStr
    code: str = Field(min_length=6, max_length=6, pattern=r"^[0-9]{6}$")


class RefreshIn(BaseModel):
    refresh_token: str = Field(min_length=32, max_length=256)


class LogoutIn(BaseModel):
    refresh_token: str | None = Field(default=None, min_length=32, max_length=256)


class SwitchTenantIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)


class ErpSessionIn(BaseModel):
    tenant_id: str | None = Field(default=None, min_length=1, max_length=36)


class TenantCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=64)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        value = value.strip()
        if not 2 <= len(value) <= 64:
            raise ValueError("name length 2~64")
        return value


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:48]
    if not slug or slug == "platform":
        slug = f"merchant-{uuid.uuid4().hex[:10]}"
    return slug


def _new_refresh_token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(48)
    return raw, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _hash_token(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def _session_factory(request: Request):
    factory = getattr(request.app.state, "identity_session_factory", None)
    if factory is None:
        raise HTTPException(503, "identity database unavailable")
    return factory


async def _redis(request: Request):
    provider = getattr(request.app.state, "redis_provider", None) or get_redis
    result = provider()
    return await result if inspect.isawaitable(result) else result


async def _rate_limit(request: Request, action: str, *, limit: int,
                      window_seconds: int) -> None:
    client_ip = request.client.host if request.client else "unknown"
    digest = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()
    key = f"commerce:identity:rate:{action}:{digest}"
    try:
        redis = await _redis(request)
        count = int(await redis.incr(key))
        if count == 1:
            await redis.expire(key, window_seconds)
    except Exception as exc:  # noqa: BLE001
        log.warning("identity rate limiter unavailable")
        raise HTTPException(503, "identity protection unavailable") from exc
    if count > limit:
        raise HTTPException(429, "too many requests",
                            headers={"Retry-After": str(window_seconds)})


async def _login_guard(request: Request, email: str) -> None:
    await _rate_limit(request, "login", limit=30, window_seconds=60)
    key = "commerce:identity:lockout:" + hashlib.sha256(
        email.encode("utf-8")).hexdigest()
    try:
        redis = await _redis(request)
        if int(await redis.get(key) or 0) >= LOGIN_FAILURE_LIMIT:
            raise HTTPException(429, "account temporarily locked, try later",
                                headers={"Retry-After": str(LOGIN_LOCKOUT_SECONDS)})
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("identity lockout store unavailable")
        raise HTTPException(503, "identity protection unavailable") from exc


async def _record_login_failure(request: Request, email: str) -> None:
    key = "commerce:identity:lockout:" + hashlib.sha256(
        email.encode("utf-8")).hexdigest()
    try:
        redis = await _redis(request)
        count = int(await redis.incr(key))
        if count == 1:
            await redis.expire(key, LOGIN_LOCKOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001
        log.warning("identity lockout store unavailable")
        raise HTTPException(503, "identity protection unavailable") from exc


async def _clear_login_failures(request: Request, email: str) -> None:
    key = "commerce:identity:lockout:" + hashlib.sha256(
        email.encode("utf-8")).hexdigest()
    try:
        await (await _redis(request)).delete(key)
    except Exception as exc:  # noqa: BLE001
        log.warning("identity lockout store unavailable")
        raise HTTPException(503, "identity protection unavailable") from exc


def _otp_keys(email: str) -> tuple[str, str, str]:
    email_hash = _hash_token(email.strip().lower())
    base = f"commerce:identity:otp:{email_hash}"
    return base, f"{base}:tries", f"{base}:consumed"


def _otp_digest(email: str, code: str) -> str:
    pepper = str(settings.COMMERCE_OTP_PEPPER or "")
    if len(pepper.encode("utf-8")) < 32:
        raise HTTPException(503, "email verification unavailable")
    return hmac.new(pepper.encode("utf-8"),
                    f"{email}:{code}".encode("utf-8"),
                    hashlib.sha256).hexdigest()


async def _send_email_code(request: Request, email: str) -> int:
    await _rate_limit(request, "email-code", limit=EMAIL_CODE_RATE_LIMIT,
                      window_seconds=60)
    otp_key, attempts_key, consumed_key = _otp_keys(email)
    redis = await _redis(request)
    code = f"{secrets.randbelow(1_000_000):06d}"
    ttl = max(60, int(settings.COMMERCE_EMAIL_CODE_TTL_SECONDS))
    code_digest = _otp_digest(email, code)
    try:
        await redis.set(otp_key, code_digest, ex=ttl)
        await redis.delete(attempts_key, consumed_key)
        sender = (getattr(request.app.state, "email_sender", None)
                  or send_email)
        await sender(
            email, "MAP 商城验证码",
            f"你的 MAP 商城验证码是：{code}，有效期 {ttl // 60} 分钟。"
            "请勿转发或向任何人泄露。",
        )
    except MailNotConfigured as exc:
        await redis.delete(otp_key)
        raise HTTPException(503, "email delivery unavailable") from exc
    except MailDeliveryError as exc:
        await redis.delete(otp_key)
        raise HTTPException(502, "email delivery failed") from exc
    except HTTPException:
        await redis.delete(otp_key)
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("identity email-code delivery failed")
        await redis.delete(otp_key)
        raise HTTPException(503, "email delivery unavailable") from exc
    return ttl


async def _verify_email_code(request: Request, email: str,
                             code: str | None) -> None:
    if not code or not re.fullmatch(r"[0-9]{6}", code):
        raise HTTPException(400, "invalid verification code")
    otp_key, attempts_key, consumed_key = _otp_keys(email)
    try:
        redis = await _redis(request)
        attempts = int(await redis.get(attempts_key) or 0)
        if attempts >= EMAIL_CODE_ATTEMPT_LIMIT:
            raise HTTPException(429, "too many attempts, request a new code")
        expected = await redis.get(otp_key)
        candidate = _otp_digest(email, code)
        if not expected or not hmac.compare_digest(str(expected), candidate):
            attempts = int(await redis.incr(attempts_key))
            if attempts == 1:
                await redis.expire(
                    attempts_key,
                    max(60, int(settings.COMMERCE_EMAIL_CODE_TTL_SECONDS)))
            if attempts >= EMAIL_CODE_ATTEMPT_LIMIT:
                raise HTTPException(429, "too many attempts, request a new code")
            raise HTTPException(400, "invalid verification code")
        claimed = await redis.set(consumed_key, "1", nx=True,
                                  ex=max(60, int(settings.COMMERCE_EMAIL_CODE_TTL_SECONDS)))
        if not claimed:
            raise HTTPException(400, "invalid verification code")
        await redis.delete(otp_key, attempts_key)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("identity email-code store unavailable")
        raise HTTPException(503, "identity protection unavailable") from exc


async def _token_payload(db: AsyncSession, user: models.User,
                         tenant_id: str, role: str) -> dict:
    raw, token_hash = _new_refresh_token()
    db.add(models.AuthSession(
        user_id=user.id, tenant_id=tenant_id,
        refresh_token_hash=token_hash, expires_at=_now() + REFRESH_TTL))
    access = issue_access(str(user.id), str(tenant_id), role,
                          commerce_admin=bool(user.is_commerce_admin))
    return {
        "access_token": access, "refresh_token": raw,
        "token": access, "token_type": "bearer",
        "expires_in": ACCESS_TTL_SECONDS,
    }


async def _tenant_choices(db: AsyncSession, user_id: str) -> list[dict]:
    rows = (await db.execute(
        select(models.TenantMember, models.Tenant)
        .join(models.Tenant, models.Tenant.id == models.TenantMember.tenant_id)
        .where(models.TenantMember.user_id == user_id)
        .order_by(models.Tenant.name, models.Tenant.id))).all()
    return [{"id": tenant.id, "name": tenant.name, "role": member.role,
             "commerce_kind": tenant.commerce_kind}
            for member, tenant in rows]


async def _account_scope(db: AsyncSession, user: models.User) -> tuple[str, list[dict]]:
    if user.is_commerce_admin:
        return "platform_manager", []
    choices = await _tenant_choices(db, str(user.id))
    self_operated = [item for item in choices
                     if item["commerce_kind"] == "self_operated"]
    if self_operated:
        return "self_operated", self_operated
    merchant = [item for item in choices
                if item["commerce_kind"] == "merchant"]
    return "merchant", merchant


def _erp_profile(user: models.User, tenant_id: str, role: str,
                 account_type: str, tenants: list[dict]) -> dict:
    store_access = account_type != "platform_manager"
    return {
        "user_id": str(user.id), "email": user.email,
        "display_name": user.display_name, "account_type": account_type,
        "tenant_id": tenant_id, "role": role,
        "store_access": store_access, "tenants": tenants,
    }


async def _optional_identity(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer)
        ) -> dict | None:
    if credentials is None:
        return None
    try:
        claims = verify_access(credentials.credentials)
    except CommerceTokenConfigError as exc:
        log.error("Commerce token authority is unavailable")
        raise HTTPException(503, "identity token authority unavailable") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, "invalid token") from exc
    factory = await _session_factory(request)
    async with factory() as db:
        if await db.get(models.RevokedToken, claims["jti"]):
            raise HTTPException(401, "token revoked")
        user = await db.get(models.User, claims["sub"])
        if user is None or user.disabled_at is not None:
            raise HTTPException(403, "account disabled or unavailable")
        if claims["commerce_admin"] is not bool(user.is_commerce_admin):
            raise HTTPException(401, "identity permissions changed; sign in again")
        member = await db.scalar(select(models.TenantMember).where(
            models.TenantMember.user_id == claims["sub"],
            models.TenantMember.tenant_id == claims["tid"]))
        if member is None or member.role != claims["role"]:
            raise HTTPException(403, "membership no longer active")
        return {"user": user, "tenant_id": claims["tid"],
                "role": member.role, "claims": claims,
                "request": request}


async def _current_identity(current: dict | None = Depends(_optional_identity)) -> dict:
    if current is None:
        raise HTTPException(401, "missing bearer token",
                            headers={"WWW-Authenticate": "Bearer"})
    return current


def create_app(session_factory=None, *, redis_provider=None,
               email_sender=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = None
        if session_factory is None:
            engine = create_identity_engine()
            app.state.identity_session_factory = create_identity_session_factory(engine)
        try:
            yield
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title="Commerce Identity", version="1.0.0", lifespan=lifespan)
    app.state.identity_session_factory = session_factory
    app.state.redis_provider = redis_provider
    app.state.email_sender = (email_sender
                              if settings.ENV != "production" else None)

    from MAPstore.identity.owner_api import register_owner_routes
    from MAPstore.identity.admin_api import register_admin_routes
    register_owner_routes(app, session_factory=_session_factory,
                          account_scope=_account_scope, erp_profile=_erp_profile)
    register_admin_routes(app, session_factory=_session_factory,
                          current_identity=_current_identity, tenant_choices=_tenant_choices)

    @app.middleware("http")
    async def identity_fact_cache_control(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(("/internal/identity/", "/v1/platform/")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/readyz")
    async def readyz(request: Request):
        factory = await _session_factory(request)
        try:
            async with factory() as db:
                await db.execute(text("SELECT 1"))
                if settings.ENV == "production":
                    await require_identity_audit_runtime_privileges(db)
            await (await _redis(request)).ping()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(503, "identity dependency unavailable") from exc
        if len(str(settings.COMMERCE_OTP_PEPPER or "").encode("utf-8")) < 32:
            raise HTTPException(503, "identity verification unavailable")
        try:
            validate_signing_configuration()
        except CommerceTokenConfigError as exc:
            raise HTTPException(503, "identity signing authority unavailable") from exc
        if request.app.state.email_sender is None:
            smtp = smtp_configuration_status(require_configured=True)
            if not smtp["ready"]:
                raise HTTPException(503, "identity verification unavailable")
        return {"ok": True}

    @app.post(f"{router_prefix}/register", status_code=201)
    async def register(body: RegisterIn, request: Request):
        await _rate_limit(request, "register", limit=5, window_seconds=60)
        email = str(body.email).strip().lower()
        if settings.COMMERCE_REQUIRE_EMAIL_CODE:
            await _verify_email_code(request, email, body.code)
        factory = await _session_factory(request)
        async with factory() as db:
            if await db.scalar(select(models.User.id).where(
                    models.User.email == email)):
                raise HTTPException(409, "email already registered")
            display = body.display_name.strip()[:128] or email.split("@", 1)[0]
            tenant_name = body.tenant_name or email.split("@", 1)[0]
            slug = _slugify(tenant_name)
            if await db.scalar(select(models.Tenant.id).where(
                    models.Tenant.slug == slug)):
                slug = f"{slug[:36]}-{uuid.uuid4().hex[:10]}"
            user = models.User(
                email=email, password_hash=hash_password(body.password),
                display_name=display, is_commerce_admin=False)
            tenant = models.Tenant(
                name=tenant_name, slug=slug, commerce_kind="merchant", plan="free")
            db.add_all([user, tenant])
            await db.flush()
            db.add(models.TenantMember(
                tenant_id=tenant.id, user_id=user.id, role="owner"))
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise HTTPException(409, "account or tenant already exists") from exc
            return {"user_id": str(user.id), "tenant_id": str(tenant.id)}

    @app.post(f"{router_prefix}/email-code")
    async def email_code(body: EmailCodeIn, request: Request):
        email = str(body.email).strip().lower()
        ttl = await _send_email_code(request, email)
        return {"sent": True, "expires_in": ttl}

    @app.post(f"{router_prefix}/login")
    async def login(body: LoginIn, request: Request):
        email = str(body.email).strip().lower()
        await _login_guard(request, email)
        factory = await _session_factory(request)
        async with factory() as db:
            user = await db.scalar(select(models.User).where(
                models.User.email == email))
            valid_password = verify_password(
                body.password, user.password_hash if user and user.password_hash
                else _DUMMY_PASSWORD_HASH)
            if not user or not user.password_hash or not valid_password:
                await _record_login_failure(request, email)
                raise HTTPException(401, "invalid credentials")
            if user.disabled_at is not None:
                raise HTTPException(403, "account disabled")
            choices = await _tenant_choices(db, str(user.id))
            if not choices:
                raise HTTPException(403, "no active tenant membership")
            account_type, visible_choices = await _account_scope(db, user)
            selectable = choices if account_type == "platform_manager" else visible_choices
            selected = next((item for item in selectable
                             if item["id"] == body.tenant_id), None) if body.tenant_id else choices[0]
            if not body.tenant_id and account_type != "platform_manager":
                selected = visible_choices[0] if visible_choices else None
            if selected is None:
                raise HTTPException(403, "not a member of tenant")
            await _clear_login_failures(request, email)
            payload = await _token_payload(
                db, user, selected["id"], selected["role"])
            payload.update({"user_id": str(user.id),
                            "tenant_id": selected["id"],
                            "tenants": visible_choices})
            await db.commit()
            return payload

    @app.post(f"{router_prefix}/login-code")
    async def login_code(body: LoginCodeIn, request: Request):
        email = str(body.email).strip().lower()
        await _rate_limit(request, "login-code", limit=15,
                          window_seconds=60)
        await _verify_email_code(request, email, body.code)
        factory = await _session_factory(request)
        async with factory() as db:
            user = await db.scalar(select(models.User).where(
                models.User.email == email))
            if user is not None and user.disabled_at is not None:
                raise HTTPException(403, "account disabled")
            if user is None:
                display = email.split("@", 1)[0][:128]
                tenant_name = display or "Commerce Store"
                slug = _slugify(tenant_name)
                if await db.scalar(select(models.Tenant.id).where(
                        models.Tenant.slug == slug)):
                    slug = f"{slug[:36]}-{uuid.uuid4().hex[:10]}"
                user = models.User(email=email, password_hash=None,
                                   display_name=display,
                                   is_commerce_admin=False)
                tenant = models.Tenant(
                    name=tenant_name, slug=slug,
                    commerce_kind="merchant", plan="free")
                db.add_all([user, tenant])
                await db.flush()
                db.add(models.TenantMember(
                    tenant_id=tenant.id, user_id=user.id, role="owner"))
                await db.flush()
            choices = await _tenant_choices(db, str(user.id))
            if not choices:
                raise HTTPException(403, "no active tenant membership")
            account_type, visible_choices = await _account_scope(db, user)
            selectable = choices if account_type == "platform_manager" else visible_choices
            if not selectable:
                raise HTTPException(403, "no active tenant membership")
            selected = selectable[0]
            payload = await _token_payload(
                db, user, selected["id"], selected["role"])
            payload.update({"user_id": str(user.id),
                            "tenant_id": selected["id"],
                            "tenants": visible_choices})
            await db.commit()
            return payload

    @app.post(f"{router_prefix}/refresh")
    async def refresh(body: RefreshIn, request: Request):
        await _rate_limit(request, "refresh", limit=30, window_seconds=60)
        token_hash = _hash_token(body.refresh_token)
        factory = await _session_factory(request)
        async with factory() as db:
            session = await db.scalar(select(models.AuthSession).where(
                models.AuthSession.refresh_token_hash == token_hash
            ).with_for_update())
            now = _now()
            if (session is None or session.revoked_at is not None
                    or session.expires_at.replace(tzinfo=timezone.utc) <= now):
                raise HTTPException(401, "invalid refresh token")
            user = await db.get(models.User, session.user_id)
            member = await db.scalar(select(models.TenantMember).where(
                models.TenantMember.user_id == session.user_id,
                models.TenantMember.tenant_id == session.tenant_id))
            if user is None or user.disabled_at is not None or member is None:
                raise HTTPException(403, "membership no longer active")
            if not user.is_commerce_admin:
                account_type, scoped = await _account_scope(db, user)
                if session.tenant_id not in {item["id"] for item in scoped}:
                    raise HTTPException(403, "tenant is outside current Commerce scope")
            old_access_tokens = []
            # Refresh tokens are opaque and only their hashes are persisted.
            payload = await _token_payload(db, user, session.tenant_id, member.role)
            new_hash = _hash_token(payload["refresh_token"])
            await db.flush()
            replacement = await db.scalar(select(models.AuthSession).where(
                models.AuthSession.refresh_token_hash == new_hash))
            session.revoked_at = now
            session.rotated_to_id = replacement.id if replacement else None
            payload.update({"user_id": str(user.id),
                            "tenant_id": session.tenant_id})
            await db.commit()
            return payload

    @app.post(f"{router_prefix}/logout", status_code=204)
    async def logout(request: Request, body: LogoutIn | None = None,
                     current: dict | None = Depends(_optional_identity)):
        factory = await _session_factory(request)
        async with factory() as db:
            if current:
                claims = current["claims"]
                expiry = datetime.fromtimestamp(claims["exp"], tz=timezone.utc)
                db.add(models.RevokedToken(
                    jti=claims["jti"], user_id=claims["sub"],
                    expires_at=expiry))
            if body and body.refresh_token:
                session = await db.scalar(select(models.AuthSession).where(
                    models.AuthSession.refresh_token_hash ==
                    _hash_token(body.refresh_token)).with_for_update())
                if session and session.revoked_at is None:
                    session.revoked_at = _now()
            await db.commit()
        return None

    @app.post(f"{router_prefix}/switch-tenant")
    async def switch_tenant(request: Request, body: SwitchTenantIn,
                            current: dict = Depends(_current_identity)):
        factory = await _session_factory(request)
        async with factory() as db:
            account_type, scoped = await _account_scope(db, current["user"])
            selected = next((item for item in scoped
                             if item["id"] == body.tenant_id), None)
            if account_type == "platform_manager" or selected is None:
                raise HTTPException(403, "not a member of tenant")
            payload = await _token_payload(
                db, current["user"], body.tenant_id, selected["role"])
            payload["tenant_id"] = body.tenant_id
            payload["tenants"] = scoped
            await db.commit()
            return payload

    @app.post(f"{router_prefix}/erp-session")
    async def erp_session(body: ErpSessionIn, request: Request,
                          current: dict = Depends(_current_identity)):
        # The dependency has already verified the token and membership. Resolve the
        # account's allowed Commerce stores against the authoritative identity DB.
        factory = await _session_factory(request)
        async with factory() as db:
            user = await db.get(models.User, current["user"].id)
            account_type, scoped = await _account_scope(db, user)
            if account_type == "platform_manager":
                if body.tenant_id and body.tenant_id != current["tenant_id"]:
                    raise HTTPException(403, "Commerce administrators cannot assume a tenant")
                tenant_id, role = current["tenant_id"], current["role"]
            else:
                selected = next((item for item in scoped
                                 if item["id"] == body.tenant_id), None) if body.tenant_id else None
                if body.tenant_id and selected is None:
                    raise HTTPException(403, "tenant is outside current Commerce scope")
                if selected is None:
                    selected = next((item for item in scoped
                                     if item["id"] == current["tenant_id"]), None)
                if selected is None and scoped:
                    selected = scoped[0]
                if selected is None:
                    raise HTTPException(403, "no active Commerce store")
                tenant_id, role = selected["id"], selected["role"]
            payload = await _token_payload(db, user, tenant_id, role)
            payload.update(_erp_profile(user, tenant_id, role, account_type, scoped))
            payload["tenant_id"] = tenant_id
            await db.commit()
            return payload

    @app.get(f"{router_prefix}/erp-identity")
    async def erp_identity(request: Request,
                           current: dict = Depends(_current_identity)):
        factory = await _session_factory(request)
        async with factory() as db:
            user = await db.get(models.User, current["user"].id)
            account_type, scoped = await _account_scope(db, user)
            if account_type == "platform_manager":
                tenant_id, role = current["tenant_id"], current["role"]
            else:
                selected = next((item for item in scoped
                                 if item["id"] == current["tenant_id"]), None)
                if selected is None:
                    selected = scoped[0] if scoped else None
                if selected is None:
                    raise HTTPException(403, "no active Commerce store")
                tenant_id, role = selected["id"], selected["role"]
            return _erp_profile(user, tenant_id, role, account_type, scoped)

    @app.post(f"{router_prefix}/tenants", status_code=201)
    async def create_tenant(body: TenantCreateIn, request: Request,
                            current: dict = Depends(_current_identity)):
        factory = await _session_factory(request)
        async with factory() as db:
            user = await db.get(models.User, current["user"].id)
            account_type, _scoped = await _account_scope(db, user)
            if account_type != "merchant":
                raise HTTPException(403, "only merchant accounts can create stores")
            name = body.name
            slug = _slugify(name)
            if await db.scalar(select(models.Tenant.id).where(
                    models.Tenant.slug == slug)):
                slug = f"{slug[:36]}-{uuid.uuid4().hex[:10]}"
            tenant = models.Tenant(name=name, slug=slug,
                                   commerce_kind="merchant", plan="free")
            db.add(tenant)
            await db.flush()
            membership = models.TenantMember(tenant_id=tenant.id,
                                             user_id=user.id, role="owner")
            db.add(membership)
            await db.flush()
            payload = await _token_payload(db, user, tenant.id, membership.role)
            payload.update({"user_id": str(user.id), "tenant_id": tenant.id,
                            "tenants": await _tenant_choices(db, str(user.id))})
            await db.commit()
            return payload

    @app.get(f"{router_prefix}/me")
    async def me(current: dict = Depends(_current_identity)):
        user = current["user"]
        return {"user_id": str(user.id), "email": user.email,
                "display_name": user.display_name,
                "tenant_id": current["tenant_id"], "role": current["role"]}

    @app.get(f"{router_prefix}/validate", include_in_schema=False)
    async def validate_access(response: Response,
                              current: dict = Depends(_current_identity)):
        """Return current authorization facts for Commerce service consumers."""
        user = current["user"]
        factory = await _session_factory(current["request"])
        async with factory() as db:
            account_type, scoped = await _account_scope(db, user)
            commerce_admin = bool(user.is_commerce_admin)
            if (not commerce_admin and current["tenant_id"] not in
                    {tenant["id"] for tenant in scoped}):
                raise HTTPException(403, "tenant is outside current Commerce scope")
            if account_type == "platform_manager" and not commerce_admin:
                raise HTTPException(403, "Commerce manager authority is unavailable")
        response.headers["Cache-Control"] = "no-store"
        return {
            "user_id": str(user.id), "tenant_id": current["tenant_id"],
            "role": current["role"], "account_type": account_type,
            "commerce_admin": commerce_admin,
            "store_access": account_type != "platform_manager",
            "actor_kind": "user",
        }

    return app


app = create_app()
