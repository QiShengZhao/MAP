"""agent 微服务 —— 智能体能力服务（独立自治，对外只提供 Agent 能力）。

对外 API（/v1/agents /v1/models /v1/memories /v1/skills），业务逻辑在
agent/ 包（runtime / memory / skills），鉴权与数据层复用 backend。

启动：uvicorn agent.main:app --port 8030
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import settings
from app.observability.tracing import setup_tracing
from app.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from app.api import routes_agent, routes_memory, routes_skill


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing("agent-service")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from app.infra.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "agent", port=8030)
    yield
    deregister_app(nacos_handle)


app = FastAPI(title="MAP Agent Service", version="1.0.0", lifespan=lifespan)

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

app.include_router(routes_agent.router)
app.include_router(routes_agent.models_router)
app.include_router(routes_memory.router)
app.include_router(routes_skill.router)


@app.get("/healthz")
async def healthz():
    return {"ok": True}
