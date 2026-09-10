"""注册/登录/刷新/登出/建租户 + OAuth 社交登录 + 邮箱验证码。"""
import json
import logging
import re
import secrets
import uuid

import httpx
import jwt as pyjwt
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, TypeAdapter, field_validator
from sqlalchemy import select

from app.api.deps import get_auth
from app.config import settings
from app.domain.models import (PLATFORM_TENANT_SLUG, OAuthIdentity, Tenant, TenantMember,
                               TenantPolicy, User)
from app.infra import db as db_mod
from app.infra.db import get_db
from app.infra.redis_client import get_redis
from app.security.hardening import rate_limit
from app.security.jwt_keys import issue_access, issue_refresh, revoke, verify
from app.security.mailer import MailNotConfigured, send_email
from app.security.passwords import hash_password, verify_password
from app.security.sms import SmsNotConfigured, active_provider, send_sms
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

log = logging.getLogger("api.auth")
router = APIRouter(prefix="/v1/auth", tags=["auth"])
_bearer = HTTPBearer(auto_error=False)

LOCKOUT_THRESHOLD = 5
LOCKOUT_SECONDS = 900


async def rl_login(request: Request):
    await rate_limit(request, rule=settings.RATE_LIMIT_AUTH, key_suffix="login")


async def rl_register(request: Request):
    await rate_limit(request, rule="5/minute", key_suffix="register")


async def rl_refresh(request: Request):
    await rate_limit(request, rule="30/minute", key_suffix="refresh")


async def rl_email_code(request: Request):
    await rate_limit(request, rule="3/minute", key_suffix="email-code")


class RegisterIn(BaseModel):
    email: EmailStr
    password: str
    tenant_name: str | None = None
    display_name: str = ""
    code: str = ""        # 邮箱验证码（REQUIRE_EMAIL_CODE 时必填）

    @field_validator("password")
    @classmethod
    def strong(cls, v: str) -> str:
        if len(v) < 10 or v.isalnum() or not any(c.isupper() for c in v) \
                or not any(c.isdigit() for c in v):
            raise ValueError("password must be >=10 chars with upper/digit/symbol")
        return v

    @field_validator("tenant_name")
    @classmethod
    def name_ok(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if not (2 <= len(v) <= 64):
            raise ValueError("tenant_name length 2~64")
        return v


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    tenant_id: str | None = None


class RefreshIn(BaseModel):
    refresh_token: str


class CreateTenantReq(BaseModel):
    name: str
    slug: str

    @field_validator("slug")
    @classmethod
    def unreserved_slug(cls, value: str) -> str:
        if value.strip().lower() == PLATFORM_TENANT_SLUG:
            raise ValueError("reserved platform tenant slug")
        return value


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48]
    return s if s and s != PLATFORM_TENANT_SLUG else f"org-{uuid.uuid4().hex[:8]}"


class SwitchTenantIn(BaseModel):
    tenant_id: str


def _platform_admin_emails() -> set[str]:
    raw = settings.PLATFORM_ADMIN_EMAILS.strip()
    if not raw:
        return set()
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


class EmailCodeIn(BaseModel):
    email: str  # 邮箱或手机号（E.164，如 +8613800000000）


class LoginCodeIn(BaseModel):
    email: str
    code: str


_PHONE_RE = re.compile(r"^\+?[1-9]\d{6,14}$")
_EMAIL_ADAPTER = TypeAdapter(EmailStr)


def _is_phone(target: str) -> bool:
    return bool(_PHONE_RE.fullmatch(target.replace(" ", "").replace("-", "")))


def _normalize_target(raw: str) -> str:
    """归一化发码目标：邮箱小写；手机号去空格/连字符并校验格式。"""
    t = (raw or "").strip()
    if _is_phone(t):
        return t.replace(" ", "").replace("-", "")
    try:
        return _EMAIL_ADAPTER.validate_python(t).lower()
    except Exception:
        raise HTTPException(422, "invalid email or phone number")


async def _send_email_code(target: str) -> int:
    """生成/覆盖验证码并经邮件/短信下发；返回有效期（秒）。"""
    r = await get_redis()
    code = f"{secrets.randbelow(10 ** 6):06d}"
    await r.set(f"auth:otp:{target}", code, ex=settings.EMAIL_CODE_TTL_SECONDS)
    await r.delete(f"auth:otp:tries:{target}")
    body = (f"你的 MAP 平台验证码是：{code}，"
            f"有效期 {settings.EMAIL_CODE_TTL_SECONDS // 60} 分钟，请勿泄露给他人。")
    try:
        if _is_phone(target):
            await send_sms(target, body)
        else:
            await send_email(target, "MAP 验证码", body)
    except (MailNotConfigured, SmsNotConfigured):
        raise HTTPException(503, "message service not configured")
    except Exception as e:  # noqa: BLE001 —— 发送失败不透漏细节
        log.warning("send otp failed target=%s err=%s", target, e)
        raise HTTPException(502, "failed to send verification code")
    return settings.EMAIL_CODE_TTL_SECONDS


async def _verify_email_code(target: str, code: str) -> None:
    """校验验证码：成功后即失效；错误 5 次锁定，需重新获取。"""
    r = await get_redis()
    tries_key = f"auth:otp:tries:{target}"
    if int(await r.get(tries_key) or 0) >= 5:
        raise HTTPException(429, "too many attempts, request a new code")
    real = await r.get(f"auth:otp:{target}")
    if not real or real != (code or "").strip():
        pipe = r.pipeline()
        pipe.incr(tries_key)
        pipe.expire(tries_key, settings.EMAIL_CODE_TTL_SECONDS)
        await pipe.execute()
        raise HTTPException(400, "invalid verification code")
    await r.delete(f"auth:otp:{target}")
    await r.delete(tries_key)


@router.post("/email-code", dependencies=[Depends(rl_email_code)])
async def email_code(body: EmailCodeIn):
    """发送验证码（邮箱/手机号，注册与验证码登录共用）。"""
    target = _normalize_target(body.email)
    ttl = await _send_email_code(target)
    resp = {"sent": True, "expires_in": ttl}
    # 仅非生产且对应通道未配置时回显（本地调试用）
    dev_echo = settings.ENV in ("dev", "test") and (
        (_is_phone(target) and not active_provider())
        or (not _is_phone(target) and not settings.SMTP_HOST))
    if dev_echo:
        r = await get_redis()
        resp["debug_code"] = await r.get(f"auth:otp:{target}")
    return resp


@router.post("/register", status_code=201, dependencies=[Depends(rl_register)])
async def register(body: RegisterIn):
    email = str(body.email).lower()
    if settings.REQUIRE_EMAIL_CODE:
        await _verify_email_code(email, body.code)
    tenant_name = body.tenant_name or email.split("@")[0]
    async with db_mod.session_factory() as db:
        if await db.scalar(select(User).where(User.email == email)):
            raise HTTPException(409, "email already registered")
        user = User(email=email, password_hash=hash_password(body.password),
                    display_name=body.display_name,
                    is_platform_admin=email in _platform_admin_emails())
        slug = _slugify(tenant_name)
        # Public registration always creates an ordinary merchant tenant.
        # Self-operated classification is a platform-admin-only operation.
        tenant = Tenant(name=tenant_name, slug=slug, plan="free",
                        commerce_kind="merchant")
        db.add_all([user, tenant])
        await db.flush()
        db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
        db.add(TenantPolicy(tenant_id=tenant.id,
                            approval_required_tools=["deploy_to_production"]))
        # #42：注册即 seed 计费账户，避免 billing_accounts 长期为 0
        from app.platform_services.billing import BillingService
        await BillingService.get_account(db, tenant.id)
        await db.commit()
        log.info("tenant registered tenant=%s", tenant.id)
        return {"user_id": str(user.id), "tenant_id": str(tenant.id)}


@router.post("/login", dependencies=[Depends(rl_login)])
async def login(body: LoginIn, request: Request):
    r = await get_redis()
    lock_key = f"auth:lockout:{body.email}"

    fails = int(await r.get(lock_key) or 0)
    if fails >= LOCKOUT_THRESHOLD:
        raise HTTPException(429, "account temporarily locked, try later",
                            headers={"Retry-After": str(LOCKOUT_SECONDS)})

    async with db_mod.session_factory() as db:
        user = await db.scalar(select(User).where(User.email == body.email))
        if not user or not user.password_hash \
                or not verify_password(body.password, user.password_hash):
            pipe = r.pipeline()
            pipe.incr(lock_key)
            pipe.expire(lock_key, LOCKOUT_SECONDS)
            await pipe.execute()
            log.warning("login failed email=%s ip=%s", body.email,
                        request.client.host if request.client else "?")
            raise HTTPException(401, "invalid credentials")

        if user.disabled_at is not None:
            raise HTTPException(403, "account disabled")

        members = (await db.execute(select(TenantMember, Tenant)
                    .join(Tenant, Tenant.id == TenantMember.tenant_id)
                    .where(TenantMember.user_id == user.id))).all()
        if not members:
            raise HTTPException(403, "no active tenant membership")
        if body.tenant_id:
            picked = next((m for m in members if str(m[1].id) == body.tenant_id), None)
            if not picked:
                raise HTTPException(403, "not a member of tenant")
            member, tenant = picked[0], picked[1]
        else:
            member, tenant = members[0][0], members[0][1]

    await r.delete(lock_key)
    # 审计：记录登录来源客户端（X-Client 优先，否则 UA；Tauri 桌面壳带 MAP-Desktop UA）
    log.info("login ok email=%s tenant=%s client=%s", body.email, member.tenant_id,
             request.headers.get("x-client") or request.headers.get("user-agent", "?"))
    padm = bool(user.is_platform_admin)
    access = issue_access(str(user.id), str(member.tenant_id), member.role,
                          platform_admin=padm)
    refresh = issue_refresh(str(user.id), str(member.tenant_id), platform_admin=padm)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token": access,
        "token_type": "bearer",
        "expires_in": settings.JWT_ACCESS_TTL_SECONDS,
        "tenants": [{"id": t[1].id, "name": t[1].name, "role": t[0].role} for t in members],
    }


@router.post("/login-code", dependencies=[Depends(rl_login)])
async def login_code(body: LoginCodeIn, request: Request):
    """验证码登录（邮箱/手机号）：验证码即身份凭证；未注册时自动创建账号+租户。"""
    target = _normalize_target(body.email)
    await _verify_email_code(target, body.code)
    is_phone = _is_phone(target)

    async with db_mod.session_factory() as db:
        col = User.phone if is_phone else User.email
        user = await db.scalar(select(User).where(col == target))
        if user and user.disabled_at is not None:
            raise HTTPException(403, "account disabled")
        if not user:  # 首次登录即注册（同 register 语义）
            if is_phone:
                display = target[:3] + "****" + target[-4:] if len(target) > 7 else target
            else:
                display = target.split("@")[0]
            user = User(email=None if is_phone else target, phone=target if is_phone else None,
                        password_hash=None, display_name=display,
                        is_platform_admin=(not is_phone
                                           and target in _platform_admin_emails()))
            tenant = Tenant(name=display, slug=_slugify(display), plan="free",
                            commerce_kind="merchant")
            db.add_all([user, tenant])
            await db.flush()
            db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
            db.add(TenantPolicy(tenant_id=tenant.id,
                                approval_required_tools=["deploy_to_production"]))
            await db.commit()
            log.info("login-code registered tenant=%s target=%s", tenant.id, target)
        members = (await db.execute(select(TenantMember, Tenant)
                    .join(Tenant, Tenant.id == TenantMember.tenant_id)
                    .where(TenantMember.user_id == user.id))).all()
        if not members:
            raise HTTPException(403, "no active tenant membership")
        member, tenant = members[0][0], members[0][1]

    log.info("login-code ok target=%s tenant=%s client=%s", target, member.tenant_id,
             request.headers.get("x-client") or request.headers.get("user-agent", "?"))
    padm = bool(user.is_platform_admin)
    return {
        "access_token": issue_access(str(user.id), str(member.tenant_id),
                                     member.role, platform_admin=padm),
        "refresh_token": issue_refresh(str(user.id), str(member.tenant_id),
                                       platform_admin=padm),
        "token_type": "bearer",
        "expires_in": settings.JWT_ACCESS_TTL_SECONDS,
        "tenants": [{"id": t[1].id, "name": t[1].name, "role": t[0].role}
                    for t in members],
    }


# ---------- OAuth 社交登录/注册（GitHub / Google，海外用户） ----------
_OAUTH_STATE_TTL = 600


def _oauth_provider_cfg(provider: str) -> dict:
    """各 provider 端点与凭证；读 settings 以便测试/运行时热改。"""
    cfg = {
        "github": {
            "client_id": settings.GITHUB_CLIENT_ID,
            "client_secret": settings.GITHUB_CLIENT_SECRET,
            "authorize": "https://github.com/login/oauth/authorize",
            "token": "https://github.com/login/oauth/access_token",
            "scope": "read:user user:email",
        },
        "google": {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
            "token": "https://oauth2.googleapis.com/token",
            "scope": "openid email profile",
        },
    }.get(provider)
    if not cfg or not cfg["client_id"] or not cfg["client_secret"]:
        return {}
    return cfg


def _oauth_callback_url(provider: str) -> str:
    return (settings.PUBLIC_BASE_URL.rstrip("/") +
            f"/v1/auth/oauth/{provider}/callback")


def _oauth_frontend_redirect(access: str = "", refresh: str = "",
                             tenants: list | None = None, error: str = "") -> RedirectResponse:
    """登录完成后回跳桌面端；token 放 URL fragment（不会发给服务端/日志）。"""
    from urllib.parse import urlencode
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    if error:
        return RedirectResponse(f"{base}/desktop/#oauth_error={error}")
    frag = urlencode({"oauth_token": access, "oauth_refresh": refresh,
                      "oauth_tenants": json.dumps(tenants or [])})
    return RedirectResponse(f"{base}/desktop/#{frag}")


async def _oauth_fetch_profile(provider: str, token: str) -> dict:
    """用 provider access_token 换取归一化用户资料 {id,email,name}。"""
    async with httpx.AsyncClient(timeout=15) as hc:
        if provider == "github":
            r = await hc.get("https://api.github.com/user",
                             headers={"Authorization": f"Bearer {token}",
                                      "Accept": "application/vnd.github+json"})
            r.raise_for_status()
            data = r.json()
            email = (data.get("email") or "").strip()
            if not email:  # 非公开邮箱时回退 primary verified / noreply
                try:
                    er = await hc.get("https://api.github.com/user/emails",
                                      headers={"Authorization": f"Bearer {token}"})
                    if er.status_code == 200:
                        primary = next((e for e in er.json()
                                        if e.get("primary") and e.get("verified")), None)
                        email = (primary or {}).get("email", "")
                except httpx.HTTPError:
                    pass
            if not email:
                email = f"{data.get('login', '')}@users.noreply.github.com"
            return {"id": str(data["id"]), "email": email.lower(),
                    "name": data.get("name") or data.get("login") or ""}
        r = await hc.get("https://openidconnect.googleapis.com/v1/userinfo",
                         headers={"Authorization": f"Bearer {token}"})
        r.raise_for_status()
        data = r.json()
        return {"id": str(data["sub"]), "email": (data.get("email") or "").lower(),
                "name": data.get("name") or data.get("email", "").split("@")[0]}


async def _oauth_upsert_user(provider: str, profile: dict):
    """已绑定→直接登录；同邮箱→绑定已有账号；否则新建用户+自有租户（同 register 语义）。"""
    async with db_mod.session_factory() as db:
        ident = await db.scalar(select(OAuthIdentity).where(
            OAuthIdentity.provider == provider,
            OAuthIdentity.provider_user_id == profile["id"]))
        if not ident:
            user = await db.scalar(select(User).where(User.email == profile["email"]))
            if user:
                db.add(OAuthIdentity(provider=provider,
                                     provider_user_id=profile["id"],
                                     user_id=user.id, email=profile["email"]))
                await db.commit()
            else:
                display = (profile["name"] or profile["email"].split("@")[0])[:128]
                user = User(email=profile["email"], password_hash=None,
                            display_name=display,
                            is_platform_admin=profile["email"] in _platform_admin_emails())
                tenant = Tenant(name=display, slug=_slugify(display), plan="free",
                                commerce_kind="merchant")
                db.add_all([user, tenant])
                await db.flush()
                db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
                db.add(TenantPolicy(tenant_id=tenant.id,
                                    approval_required_tools=["deploy_to_production"]))
                db.add(OAuthIdentity(provider=provider,
                                     provider_user_id=profile["id"],
                                     user_id=user.id, email=profile["email"]))
                await db.commit()
                log.info("oauth registered tenant=%s provider=%s",
                         tenant.id, provider)
        else:
            user = await db.get(User, ident.user_id)
        members = (await db.execute(select(TenantMember, Tenant)
                    .join(Tenant, Tenant.id == TenantMember.tenant_id)
                    .where(TenantMember.user_id == user.id))).all()
        if not members:
            raise HTTPException(403, "no active tenant membership")
        return user, members


@router.get("/oauth/providers")
async def oauth_providers():
    """前端渲染可用的社交登录按钮。"""
    return {"providers": [p for p in ("github", "google")
                          if _oauth_provider_cfg(p)]}


@router.get("/oauth/{provider}/start", dependencies=[Depends(rl_login)])
async def oauth_start(provider: str):
    cfg = _oauth_provider_cfg(provider)
    if not cfg:
        raise HTTPException(404, f"oauth provider '{provider}' not configured")
    from urllib.parse import urlencode
    state = uuid.uuid4().hex
    r = await get_redis()
    await r.set(f"oauth:state:{state}", provider, ex=_OAUTH_STATE_TTL)
    params = {
        "client_id": cfg["client_id"],
        "redirect_uri": _oauth_callback_url(provider),
        "scope": cfg["scope"],
        "state": state,
        "response_type": "code",
    }
    return RedirectResponse(f"{cfg['authorize']}?{urlencode(params)}")


@router.get("/oauth/{provider}/callback")
async def oauth_callback(provider: str, code: str = "", state: str = "",
                         error: str = ""):
    cfg = _oauth_provider_cfg(provider)
    if not cfg:
        raise HTTPException(404, f"oauth provider '{provider}' not configured")
    if error:
        return _oauth_frontend_redirect(error="provider_denied")
    r = await get_redis()
    expect = await r.get(f"oauth:state:{state}")
    if not expect or expect != provider:
        return _oauth_frontend_redirect(error="invalid_state")
    await r.delete(f"oauth:state:{state}")

    try:
        async with httpx.AsyncClient(timeout=15) as hc:
            tr = await hc.post(cfg["token"], data={
                "client_id": cfg["client_id"],
                "client_secret": cfg["client_secret"],
                "code": code,
                "redirect_uri": _oauth_callback_url(provider),
                "grant_type": "authorization_code",
            }, headers={"Accept": "application/json"})
            tr.raise_for_status()
            token = (tr.json() or {}).get("access_token", "")
            if not token:
                raise ValueError("token exchange failed")
        profile = await _oauth_fetch_profile(provider, token)
    except Exception as e:  # noqa: BLE001 —— 统一回前端错误页，不泄露细节
        log.warning("oauth callback failed provider=%s err=%s", provider, e)
        return _oauth_frontend_redirect(error="oauth_exchange_failed")

    user, members = await _oauth_upsert_user(provider, profile)
    if user.disabled_at is not None:
        return _oauth_frontend_redirect(error="account_disabled")
    member, tenant = members[0][0], members[0][1]
    padm = bool(user.is_platform_admin)
    access = issue_access(str(user.id), str(member.tenant_id), member.role,
                          platform_admin=padm)
    refresh = issue_refresh(str(user.id), str(member.tenant_id), platform_admin=padm)
    log.info("oauth login ok email=%s provider=%s tenant=%s",
             user.email, provider, member.tenant_id)
    return _oauth_frontend_redirect(
        access, refresh,
        [{"id": t[1].id, "name": t[1].name, "role": t[0].role} for t in members])


@router.post("/refresh", dependencies=[Depends(rl_refresh)])
async def refresh(body: RefreshIn):
    try:
        claims = verify(body.refresh_token)
    except pyjwt.InvalidTokenError:
        raise HTTPException(401, "invalid refresh token")
    if claims.get("typ") != "refresh":
        raise HTTPException(401, "not a refresh token")

    r = await get_redis()
    if await r.exists(f"jwt:revoked:{claims['jti']}"):
        raise HTTPException(401, "refresh token revoked")

    await revoke(claims["jti"], claims["exp"])

    async with db_mod.session_factory() as db:
        member = await db.scalar(select(TenantMember).where(
            TenantMember.user_id == claims["sub"],
            TenantMember.tenant_id == claims["tid"]))
        if not member:
            raise HTTPException(403, "membership no longer active")
        user = await db.get(User, claims["sub"])
        if user and user.disabled_at is not None:
            raise HTTPException(403, "account disabled")
        padm = bool(user and user.is_platform_admin)

    return {
        "access_token": issue_access(claims["sub"], claims["tid"], member.role,
                                      platform_admin=padm),
        "refresh_token": issue_refresh(claims["sub"], claims["tid"], platform_admin=padm),
        "token_type": "bearer",
        "expires_in": settings.JWT_ACCESS_TTL_SECONDS,
    }


@router.post("/switch-tenant")
async def switch_tenant(body: SwitchTenantIn, auth=Depends(get_auth)):
    """在线切换租户：签发新 access/refresh，不吊销当前 token（便于多标签页）。"""
    async with db_mod.session_factory() as db:
        member = await db.scalar(select(TenantMember).where(
            TenantMember.user_id == auth.user_id,
            TenantMember.tenant_id == body.tenant_id))
        if not member:
            raise HTTPException(403, "not a member of tenant")
        user = await db.get(User, auth.user_id)
        padm = bool(user and user.is_platform_admin)
        role = member.role
        if not padm:
            # The legacy generic switch endpoint is still used by a few
            # clients, so enforce the same commerce boundary as /erp-session.
            # This prevents a self operator from obtaining a merchant-scoped
            # token by bypassing the ERP-specific route.
            from app.security.erp_identity import resolve_erp_identity
            identity = await resolve_erp_identity(
                db, auth.user_id, auth.tenant_id, enforce_scope=False)
            if not any(str(t["id"]) == str(body.tenant_id)
                       for t in identity["tenants"]):
                raise HTTPException(403, "tenant is outside this account's commerce scope")
    return {
        "access_token": issue_access(auth.user_id, body.tenant_id, role,
                                    platform_admin=padm),
        "refresh_token": issue_refresh(auth.user_id, body.tenant_id, platform_admin=padm),
        "token_type": "bearer",
        "expires_in": settings.JWT_ACCESS_TTL_SECONDS,
        "tenant_id": body.tenant_id,
    }


@router.post("/logout", status_code=204)
async def logout(cred: HTTPAuthorizationCredentials = Depends(_bearer)):
    if cred:
        try:
            claims = verify(cred.credentials)
            await revoke(claims["jti"], claims["exp"])
        except Exception:
            pass


@router.post("/tenants")
async def create_tenant(req: CreateTenantReq, auth=Depends(get_auth)):
    async with db_mod.session_factory() as db:
        # The public tenant-creation contract has no ownership selector and
        # is deliberately pinned to merchant for privilege safety.
        tenant = Tenant(name=req.name, slug=req.slug, commerce_kind="merchant")
        db.add(tenant)
        await db.flush()
        db.add(TenantMember(
            tenant_id=tenant.id, user_id=auth.user_id, role="owner"))
        db.add(TenantPolicy(
            tenant_id=tenant.id,
            approval_required_tools=["deploy_to_production"]))
        await db.commit()
        return {"tenant_id": tenant.id}


@router.get("/erp-identity")
async def erp_identity(auth=Depends(get_auth), db=Depends(get_db)):
    from app.security.erp_identity import resolve_erp_identity
    return await resolve_erp_identity(db, auth.user_id, auth.tenant_id)


class ErpSessionIn(BaseModel):
    tenant_id: str | None = None


@router.post("/erp-session", dependencies=[Depends(rl_refresh)])
async def erp_session(body: ErpSessionIn, auth=Depends(get_auth), db=Depends(get_db)):
    from app.security.erp_identity import resolve_erp_identity
    identity = await resolve_erp_identity(db, auth.user_id, auth.tenant_id, enforce_scope=False)
    manager = identity["account_type"] == "platform_manager"
    if manager and not auth.is_platform_admin:
        raise HTTPException(403, "platform management session is revoked or stale")
    available_ids = [tenant["id"] for tenant in identity["tenants"]]
    target = body.tenant_id or (auth.tenant_id if manager or auth.tenant_id in available_ids
                               else available_ids[0] if available_ids else auth.tenant_id)
    if manager and target != auth.tenant_id:
        raise HTTPException(403, "platform management accounts cannot switch stores")
    if not manager and not any(t["id"] == target for t in identity["tenants"]):
        raise HTTPException(403, "store is not available to this ERP account")
    identity = await resolve_erp_identity(db, auth.user_id, target)
    access = issue_access(auth.user_id, target, identity["role"], platform_admin=manager)
    refresh = issue_refresh(auth.user_id, target, platform_admin=manager)
    return {**identity, "access_token": access, "refresh_token": refresh, "token_type": "bearer"}
