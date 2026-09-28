"""Thor Agent 微服务：Agent 定义、执行、四引擎与三期智能闭环的运行边界。

业务实现统一位于 ``thor`` 包；鉴权、领域模型与基础设施仍复用平台层。
平台 API 暂保留同路由聚合以兼容既有单体部署。

启动：uvicorn thor.main:app --port 8030
"""
from contextlib import asynccontextmanager
import asyncio

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from thor.core.config import settings
from thor.core.db_bindings import PLATFORM
from thor.governance.readiness import check_readiness
from thor.governance.environment import validate_agent_environment
# 激活 AgentDef/WorkflowDef/Skill 的版本快照监听器。该副作用属于 Agent
# 运行边界，不能放在共享 app.domain 初始化中，否则 X 应用会反向依赖 Agent。
from thor.domain import version_models as _version_models  # noqa: F401
from thor.core.observability.tracing import setup_tracing
from thor.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from thor.api import (
    routes_agent,
    routes_annotation,
    routes_approval,
    routes_artifact,
    routes_eval,
    routes_experiment,
    routes_memory,
    routes_rsi,
    routes_run,
    routes_sandbox,
    routes_skill,
    routes_stream,
    routes_workflow,
)
from thor.control_plane import api as agent_control
from thor import internal_api


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_agent_environment(settings.ENV, settings.THOR_AGENT_ENV)
    setup_tracing("thor-agent")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from thor.core.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "thor-agent", port=8030)
    from thor.intelligence.trajectory_archive import trajectory_archive_loop
    archive_worker = asyncio.create_task(trajectory_archive_loop())
    from thor.connectors.lifecycle import start_registered_workers
    connector_workers = start_registered_workers()
    try:
        yield
    finally:
        archive_worker.cancel()
        for worker in connector_workers:
            worker.cancel()
        await asyncio.gather(archive_worker, *connector_workers, return_exceptions=True)
        deregister_app(nacos_handle)


app = FastAPI(title="Thor Agent Service", version="1.0.0", lifespan=lifespan)

app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(BodySizeLimitMiddleware)
if settings.ENV == "production":
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=[*settings.TRUSTED_HOSTS, "thor-agent"],
    )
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
for _routes in (
    routes_run,
    routes_stream,
    routes_approval,
    routes_artifact,
    routes_sandbox,
    routes_workflow,
    routes_eval,
    routes_annotation,
    routes_rsi,
    routes_experiment,
):
    app.include_router(_routes.router)
app.include_router(agent_control.router)
app.include_router(routes_workflow.runs_router)
app.include_router(internal_api.router)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    return await check_readiness(PLATFORM)
