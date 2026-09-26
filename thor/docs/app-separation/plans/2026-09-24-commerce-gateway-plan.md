# Commerce 自有网关切片

## 目标

建立只依赖 Commerce 源码的独立 HTTP 网关，为后续替换 Thor 公网代理提供可测试的入口。此切片不切换现有流量，也不冒充 Commerce 身份已迁移。

## 测试先行

1. 请求级测试覆盖 Catalog/Order/Support/ERP 的路由优先级、静态入口、方法、查询参数、请求体、响应 cookie 和错误状态。
2. 未配置上游返回 503；`/internal/*`、未知 `/v1/platform/*` 与路径前缀混淆均不转发；`/v1/auth/*` 在身份服务缺失时 503。
3. 为网关增添不复制 `thor/` 或 `thor_platform/` 的独立镜像阶段，并以契约测试保证 COPY 边界。

## 实施和验收

- 在 `MAPstore/gateway/` 实现路由与 HTTP 转发；只用 `COMMERCE_*_URL` 配置，不复用 Thor Settings/JWT。
- 同步更新根 `README.md` 与 Commerce README；记录既有 Compose/K8s 尚未切流。
- 运行定向测试、Dockerfile 边界脚本、`git diff --check`；网关镜像构建取决于本机 Docker 守护进程。
