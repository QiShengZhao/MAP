from contextlib import asynccontextmanager
import json as _json
import mimetypes
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (FileResponse, RedirectResponse, Response,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from thor_platform.config import settings
from thor_platform.object_storage import object_storage
from thor_platform.db_bindings import PLATFORM
from thor.governance.readiness import check_readiness
from thor.governance.environment import validate_agent_environment
from thor_platform.observability.tracing import setup_tracing
from thor_platform.observability.http_contract import install_http_contract
from thor.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from thor.platform.infra.ai_crawler import AICrawlerMiddleware, ga_ai_crawler_gtag_snippet
from thor.platform.api import (routes_auth, routes_workspace, routes_usage,
                               routes_policy, routes_admin, routes_billing,
                               routes_risk, routes_internal, routes_ws,
                               routes_platform, routes_platform_ops, routes_site,
                               routes_mcp, routes_platform_agent,
                               routes_agent_accounts, routes_data_platform,
                               routes_metrics, routes_dataset_metadata,
                               routes_store_gateway)
from thor.api import (routes_run, routes_stream, routes_approval, routes_artifact,
                      routes_skill, routes_agent, routes_sandbox,
                      routes_memory, routes_workflow, routes_eval,
                      routes_annotation, routes_rsi, routes_experiment)
async def bootstrap_platform_admins():
    """启动时将 PLATFORM_ADMIN_EMAILS 白名单内的已存在账号提权为平台管理员
    （新注册账号在 register/OAuth 路径自动获得）。失败不影响启动。"""
    raw = settings.PLATFORM_ADMIN_EMAILS.strip()
    if not raw:
        return
    emails = {e.strip().lower() for e in raw.split(",") if e.strip()}
    try:
        from sqlalchemy import update
        from thor.domain.models import User
        from thor_platform.db import session_factory
        async with session_factory() as db:
            await db.execute(update(User).where(User.email.in_(emails))
                             .values(is_platform_admin=True))
            await db.commit()
    except Exception:
        pass


async def bootstrap_platform_tenant():
    """确保平台租户存在（承载自营商城商品与运费模板）。失败不影响启动。"""
    try:
        from sqlalchemy import select
        from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
        from thor_platform.db import session_factory
        async with session_factory() as db:
            t = await db.scalar(select(Tenant).where(
                Tenant.slug == PLATFORM_TENANT_SLUG))
            if not t:
                db.add(Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                              plan="enterprise", commerce_kind="self_operated"))
                await db.commit()
    except Exception:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_agent_environment(settings.ENV, settings.THOR_AGENT_ENV)
    setup_tracing("thor-platform")
    from thor.platform_services.log_buffer import install_log_buffer
    install_log_buffer()
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from thor_platform.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "thor-api", port=8000)
    await object_storage.ensure_bucket()
    await bootstrap_platform_admins()
    await bootstrap_platform_tenant()
    if settings.EVENT_BUS == "kafka":
        from thor.data.eventbus.kafka_client import ensure_topics
        await ensure_topics()
    try:
        yield
    finally:
        deregister_app(nacos_handle)
    if settings.EVENT_BUS == "kafka":
        from thor.data.eventbus.kafka_client import KafkaProducerHolder
        await KafkaProducerHolder.close()


app = FastAPI(title="Thor Platform",
              version="1.0.0", lifespan=lifespan)
install_http_contract(app, include_trace_middleware=False)

# ERP and Shop are MAPstore-owned applications. Keep their static roots
# independent from the legacy backend/app/static tree so a clean checkout can
# build and serve them without compatibility symlinks.
_MAPSTORE_STATIC_ROOT = Path(__file__).resolve().parents[2] / "MAPstore" / "static"
_STATIC_ROOT = Path(__file__).resolve().parent / "static"

app.add_middleware(SecurityHeadersMiddleware)
if settings.ENV == "production":
    # Commerce services call the Platform authority through Docker DNS
    # (``http://api:8000``).  Keep that internal host explicit even when the
    # public allow-list only contains internet-facing domains; otherwise a
    # valid signed internal request is rejected before route authentication.
    app.add_middleware(TrustedHostMiddleware,
                       allowed_hosts=[*settings.TRUSTED_HOSTS, "api"])
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-Request-Id", "X-Correlation-Id", "X-Tenant-Id", "Last-Event-ID", "X-Client"],
)
# AI 爬虫监控埋点：标记请求来源 + X-AI-Crawler-Detected 响应头 + 访问日志 + 可选 GA
app.add_middleware(AICrawlerMiddleware)

for r in (routes_auth, routes_workspace, routes_run, routes_stream,
          routes_approval, routes_artifact, routes_usage, routes_skill,
          routes_agent, routes_policy, routes_sandbox, routes_admin,
          routes_billing, routes_risk, routes_internal, routes_ws,
          routes_memory, routes_platform, routes_platform_ops, routes_site,
          routes_store_gateway, routes_workflow, routes_mcp, routes_platform_agent,
          routes_agent_accounts, routes_eval, routes_annotation,
          routes_data_platform, routes_metrics, routes_dataset_metadata, routes_rsi,
          routes_experiment):
    app.include_router(r.router)
app.include_router(routes_agent.models_router)
app.include_router(routes_workflow.runs_router)

@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    return await check_readiness(PLATFORM)

# 子域名入口：admin.metaflowing.com 直达管理端（重定向到 /admin/ 路径）、
# erp.metaflowing.com 直达商家后台（重定向 /erp/）。www 走官网/桌面端。
# 页面路径用 307 重定向而非透明改写：浏览器 URL 必须与 SPA basename 对齐，
# 否则 React Router 匹配不到路由导致白屏。API / 共享静态资源 / 健康检查
# 保持原样，否则子域下的 /v1、/js、/css 请求会被错误加前缀导致 404。
_SUBDOMAIN_PREFIXES = {"admin.": "/admin/", "erp.": "/erp/"}
_BARE_PUBLIC_HOST = "metaflowing.com"
_CANONICAL_PUBLIC_ORIGIN = "https://www.metaflowing.com"
_SUBDOMAIN_SKIP = ("/v1/", "/internal/", "/js/", "/css/", "/releases/",
                  "/latest-release", "/healthz", "/readyz", "/favicon")

@app.middleware("http")
async def admin_host_rewrite(request: Request, call_next):
    # 请求关联标识（B8-2）：领域事件的信封要能回答「这件事是哪次请求引发的」。
    # 设在最外层中间件，重定向分支也才带得上——那些分支同样会被排查到。
    from thor.platform.infra.trace import (get_trace_id, reset_trace_id, set_trace_id,
                                 trace_id_from_headers)
    token = set_trace_id(trace_id_from_headers(request.headers))
    try:
        response = await _admin_host_rewrite(request, call_next)
        response.headers.setdefault("X-Request-Id", get_trace_id())
        return response
    finally:
        # ContextVar 必须显式 reset：ASGI 服务器复用协程上下文，不 reset 会让
        # 下一个请求继承上一个的 id——比没有 id 更糟，因为它看起来是对的。
        reset_trace_id(token)


async def _admin_host_rewrite(request: Request, call_next):
    host = (request.headers.get("host") or "").split(":")[0].lower()
    path = request.scope["path"]
    # Production's apex domain must have one canonical origin.  Keep this
    # allow-list exact (rather than reflecting the Host header) so the
    # redirect cannot become an open redirect.  The raw path/query are
    # retained, which is important for storefront deep links and tracking
    # parameters; 308 also preserves HEAD and non-GET methods correctly.
    if settings.ENV == "production" and host == _BARE_PUBLIC_HOST:
        raw_path = request.scope.get("raw_path", path.encode("utf-8"))
        try:
            target_path = raw_path.decode("ascii")
        except UnicodeDecodeError:
            target_path = path
        raw_query = request.scope.get("query_string", b"")
        query = raw_query.decode("ascii") if raw_query else ""
        target = f"{_CANONICAL_PUBLIC_ORIGIN}{target_path}"
        if query:
            target += f"?{query}"
        return RedirectResponse(target, status_code=308)
    for prefix, base in _SUBDOMAIN_PREFIXES.items():
        if host.startswith(prefix):
            if path == "/" or path == base.rstrip("/"):
                # 子域根路径 → 带 basename 的入口（如 /erp/），浏览器 URL 对齐 SPA basename
                return RedirectResponse(base, status_code=307)
            if not path.startswith(base) and not path.startswith(_SUBDOMAIN_SKIP):
                # SPA 深链（/runs → /admin/runs）重定向；静态资源与 API 不改写
                return RedirectResponse(base + path.lstrip("/"), status_code=307)
            break
    response = await call_next(request)
    # #35：带内容哈希的 js/css 可长缓存；HTML / 未哈希源文件必须 revalidate
    if "Cache-Control" not in response.headers:
        from thor.platform.platform_services.static_fingerprint import cache_control_for_path
        if (path.endswith((".html", ".js", ".css")) or path.endswith("/")
                or "." in path.rsplit("/", 1)[-1]):
            # 仅对静态资源路径写入；API JSON 不设（保持各自策略）
            if path.startswith(("/js/", "/css/", "/admin", "/desktop",
                                "/site", "/store", "/")) and (
                    path.endswith((".html", ".js", ".css"))
                    or path.endswith("/")):
                response.headers["Cache-Control"] = cache_control_for_path(path)
    return response

# 三端分工：官网 /site/（展示 + 客户端下载）、/desktop/（仅安装客户端壳加载）、
# /admin/（管理端，另经 admin 子域直达）。静态目录已拆分，共享资源在 /js、/css。
# 权限控制在前端路由 + 后端 API 层双重把关
@app.get("/", include_in_schema=False)
async def root_entry():
    return RedirectResponse("/site/")

@app.get("/admin", include_in_schema=False)
async def admin_entry():
    return RedirectResponse("/admin/")


@app.head("/admin", include_in_schema=False)
async def admin_head_entry():
    return RedirectResponse("/admin/")

@app.get("/desktop", include_in_schema=False)
async def desktop_entry():
    return RedirectResponse("/desktop/")


@app.get("/desktop/{rest:path}", include_in_schema=False)
async def desktop_spa(rest: str):
    root = (_STATIC_ROOT / "desktop").resolve()
    target = (root / rest).resolve()
    if rest and target.is_relative_to(root) and target.is_file():
        return FileResponse(target)
    return FileResponse(root / "index.html")


@app.head("/desktop/{rest:path}", include_in_schema=False)
async def desktop_spa_head(rest: str):
    return _spa_head(_STATIC_ROOT / "desktop", rest)

@app.get("/admin.html", include_in_schema=False)
async def admin_legacy():  # 旧入口兼容（拆分前的单页管理端地址）
    return RedirectResponse("/admin/")

@app.get("/shop", include_in_schema=False)
async def shop_entry():  # 商城独立站门面（React 商城前台 SPA）
    return RedirectResponse("/store/", status_code=301)


@app.get("/shopfront", include_in_schema=False)
async def shopfront_legacy():  # 旧版静态商城入口（已下线）→ 新前台
    return RedirectResponse("/store/", status_code=301)


@app.get("/shopfront/", include_in_schema=False)
async def shopfront_legacy_slash():  # 旧版静态商城（已下线）→ 新前台
    return RedirectResponse("/store/", status_code=301)


@app.get("/erp", include_in_schema=False)
async def erp_entry():  # ERP 工作台（与 shop 同源同库，商家后台）
    return RedirectResponse("/erp/")


@app.head("/erp", include_in_schema=False)
async def erp_head_entry():
    return RedirectResponse("/erp/")


@app.get("/erp/{rest:path}", include_in_schema=False)
async def erp_spa(rest: str):
    # ERP 为 React SPA：带后缀的静态资源按文件返回，其余深链回退入口 HTML
    root = (_MAPSTORE_STATIC_ROOT / "erp").resolve()
    p = (root / rest).resolve()
    if rest and p.is_relative_to(root) and p.is_file():
        return FileResponse(p)
    return FileResponse(root / "index.html")


def _spa_head(root: Path, rest: str) -> Response:
    """Return SPA/static status metadata without reading an HTML body."""
    root = root.resolve()
    target = (root / rest).resolve()
    if not (rest and target.is_relative_to(root) and target.is_file()):
        target = root / "index.html"
    if not target.is_file():
        return Response(status_code=404)
    media_type, _ = mimetypes.guess_type(target.name)
    headers = {"Content-Length": str(target.stat().st_size)}
    if media_type:
        headers["Content-Type"] = media_type
    return Response(status_code=200, headers=headers)


@app.head("/erp/{rest:path}", include_in_schema=False)
async def erp_spa_head(rest: str):
    return _spa_head(_MAPSTORE_STATIC_ROOT / "erp", rest)


@app.get("/admin/{rest:path}", include_in_schema=False)
async def admin_spa(rest: str):
    # 管理端为 React SPA（console 构建产物）：静态资源按文件返回，
    # 其余深链回退入口 HTML（含路径穿越防护：is_relative_to 校验）
    # 使用模块绝对路径，避免从仓库根目录、容器工作目录等不同 cwd 启动时 500。
    root = (_STATIC_ROOT / "admin").resolve()
    p = (root / rest).resolve()
    if rest and p.is_relative_to(root) and p.is_file():
        return FileResponse(p)
    return FileResponse(root / "index.html")


@app.head("/admin/{rest:path}", include_in_schema=False)
async def admin_spa_head(rest: str):
    return _spa_head(_STATIC_ROOT / "admin", rest)


@app.get("/orders", include_in_schema=False)
async def orders_entry():
    return RedirectResponse("/desktop/#/orders")

@app.get("/latest-release", include_in_schema=False)
async def latest_release():
    """官网下载区数据源（同源，满足 CSP connect-src 'self'），缓存 10 分钟。
    优先读 MinIO 镜像元数据（私有仓库访客无法直连 GitHub）；
    无镜像时回退代理 GitHub Release API；均失败返回空由前端降级。"""
    import time as _time
    import httpx as _httpx
    now = _time.monotonic()
    cache = getattr(latest_release, "_cache", None)
    if cache and now - cache[0] < 600:
        return Response(cache[1], media_type="application/json",
                        headers={"Cache-Control": "public, max-age=300"})
    # 1) 自托管镜像：releases/latest.json（资产走同源 /releases/{name} 下载）
    try:
        meta = _json.loads(await object_storage.get("releases/latest.json"))
        payload = _json.dumps({
            "tag": meta.get("tag", ""),
            "assets": [{"name": a["name"], "url": f"/releases/{a['name']}"}
                       for a in meta.get("assets", [])],
        })
        latest_release._cache = (now, payload)
        return Response(payload, media_type="application/json",
                        headers={"Cache-Control": "public, max-age=300"})
    except Exception:
        pass
    # 2) 回退：代理 GitHub API（仓库公开时可用；注意 /releases/latest 不含
    # prerelease，故取列表首个非 draft）
    try:
        async with _httpx.AsyncClient(timeout=8) as cli:
            r = await cli.get(
                "https://api.github.com/repos/QiShengZhao/MAP/releases",
                params={"per_page": 5},
                headers={"Accept": "application/vnd.github+json"})
            r.raise_for_status()
            d = next((x for x in r.json() if not x.get("draft")), {})
            payload = _json.dumps({
                "tag": d.get("tag_name", ""),
                "assets": [{"name": a["name"], "url": a["browser_download_url"]}
                           for a in d.get("assets", [])],
            })
            latest_release._cache = (now, payload)
            return Response(payload, media_type="application/json",
                            headers={"Cache-Control": "public, max-age=300"})
    except Exception:
        return Response(_json.dumps({"tag": "", "assets": []}),
                        media_type="application/json",
                        headers={"Cache-Control": "no-store"})


@app.get("/releases/{name}", include_in_schema=False)
async def release_download(name: str):
    """桌面端安装包同源下载：从 MinIO releases/ 镜像流式分发。
    镜像由 backend/scripts/sync_releases.py 从 GitHub Release 同步。"""
    import re as _re
    if not _re.fullmatch(r"[\w.\-]+", name):  # 防路径穿越
        raise HTTPException(404, "not found")
    key = f"releases/{name}"
    # 先取元信息；流式读取由生成器自持客户端生命周期（若在外层 async with
    # 里 return，客户端会在响应体消费前被关闭，导致下载中断）
    try:
        async with object_storage._client() as s3:
            meta = await s3.head_object(Bucket=settings.S3_BUCKET, Key=key)
    except Exception:
        raise HTTPException(404, "not found")

    async def chunks():
        async with object_storage._client() as s3:
            resp = await s3.get_object(Bucket=settings.S3_BUCKET, Key=key)
            body = resp["Body"]
            try:
                while True:
                    chunk = await body.read(1 << 20)
                    if not chunk:
                        break
                    yield chunk
            finally:
                r = body.close()  # aiobotocore 的 close 为同步；兼容协程实现
                if hasattr(r, "__await__"):
                    await r

    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    size = meta.get("ContentLength")
    if size:
        headers["Content-Length"] = str(size)
    return StreamingResponse(chunks(),
                             media_type="application/octet-stream",
                             headers=headers)

@app.get("/client-config.js", include_in_schema=False)
async def client_config():
    """运行时注入前端配置（须在 api.js 之前加载）。
    同源服务，符合 CSP script-src 'self'；部署时经 PUBLIC_API_BASE 指向 API 网关。
    配置 GA_MEASUREMENT_ID 时注入商城前台真人流量 gtag 埋点片段
    （ga_ai_crawler_gtag_snippet 输出，label=Human，与爬虫 MP 事件同维度）。"""
    base = settings.PUBLIC_API_BASE.strip().rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        base = ""  # 非法值降级为同源，避免注入风险
    ga_id = (settings.GA_MEASUREMENT_ID or "").strip()
    lines = [f"window.API_BASE = {_json.dumps(base)};",
             f"window.GA_MEASUREMENT_ID = {_json.dumps(ga_id)};"]
    if ga_id:
        # 注入 ga_ai_crawler_gtag_snippet() 的输出；前台每次路由切换调用
        lines.append(f"window.SF_PAGEVIEW_EVENT = function () {{ "
                     f"{ga_ai_crawler_gtag_snippet('Human')} }};")
    js = "\n".join(lines) + "\n"
    return Response(js, media_type="application/javascript",
                    headers={"Cache-Control": "no-store"})

app.mount("/", StaticFiles(directory=_STATIC_ROOT,
                           html=True), name="console")
