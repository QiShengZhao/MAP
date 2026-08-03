from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import settings
from app.infra.object_storage import object_storage
from app.observability.tracing import setup_tracing
from app.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from app.api import (routes_auth, routes_workspace, routes_run, routes_stream,
                     routes_approval, routes_artifact, routes_usage,
                     routes_skill, routes_agent, routes_policy,
                     routes_sandbox, routes_admin, routes_billing,
                     routes_risk, routes_internal, routes_ws, routes_memory)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing("agent-api")
    await object_storage.ensure_bucket()
    if settings.EVENT_BUS == "kafka":
        from app.eventbus.kafka_client import ensure_topics
        await ensure_topics()
    yield
    if settings.EVENT_BUS == "kafka":
        from app.eventbus.kafka_client import KafkaProducerHolder
        await KafkaProducerHolder.close()


app = FastAPI(title="Multi-Tenant Distributed AI Agent Platform",
              version="1.0.0", lifespan=lifespan)

app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(BodySizeLimitMiddleware)
if settings.ENV == "production":
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.TRUSTED_HOSTS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-Tenant-Id", "Last-Event-ID", "X-Client"],
)

for r in (routes_auth, routes_workspace, routes_run, routes_stream,
          routes_approval, routes_artifact, routes_usage, routes_skill,
          routes_agent, routes_policy, routes_sandbox, routes_admin,
          routes_billing, routes_risk, routes_internal, routes_ws,
          routes_memory):
    app.include_router(r.router)

@app.get("/healthz")
async def healthz():
    return {"ok": True}

# 子域名入口：admin.cabvqfg.kdns.fr 直达管理端（透明改写到 /admin/ 路径），
# www.cabvqfg.kdns.fr 走官网/桌面端。静态资源均从根路径加载，改写仅限页面路径
_ADMIN_HOST_PREFIX = "admin."

@app.middleware("http")
async def admin_host_rewrite(request: Request, call_next):
    host = (request.headers.get("host") or "").split(":")[0].lower()
    path = request.scope["path"]
    if host.startswith(_ADMIN_HOST_PREFIX) and path == "/":
        request.scope["path"] = "/admin/"
    return await call_next(request)

# 双端入口：/desktop/（桌面端工作台）与 /admin/（管理端控制台）。
# 静态目录已拆分：app/static/desktop、app/static/admin，共享资源在 /js、/css。
# 权限控制在前端路由 + 后端 API 层双重把关
@app.get("/", include_in_schema=False)
async def root_entry():
    return RedirectResponse("/desktop/")

@app.get("/admin", include_in_schema=False)
async def admin_entry():
    return RedirectResponse("/admin/")

@app.get("/desktop", include_in_schema=False)
async def desktop_entry():
    return RedirectResponse("/desktop/")

@app.get("/admin.html", include_in_schema=False)
async def admin_legacy():  # 旧入口兼容（拆分前的单页管理端地址）
    return RedirectResponse("/admin/")

@app.get("/client-config.js", include_in_schema=False)
async def client_config():
    """运行时注入前端配置（须在 api.js 之前加载）。
    同源服务，符合 CSP script-src 'self'；部署时经 PUBLIC_API_BASE 指向 API 网关。"""
    import json as _json
    base = settings.PUBLIC_API_BASE.strip().rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        base = ""  # 非法值降级为同源，避免注入风险
    js = f"window.API_BASE = {_json.dumps(base)};\n"
    return Response(js, media_type="application/javascript",
                    headers={"Cache-Control": "no-store"})

app.mount("/", StaticFiles(directory="app/static", html=True), name="console")
