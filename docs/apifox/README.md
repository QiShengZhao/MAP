# Apifox API 导入

导入文件：[`openapi.json`](./openapi.json)

在 Apifox 中选择「导入数据 → OpenAPI/Swagger」，上传 `openapi.json` 即可。默认 server 是：

```text
http://localhost:8000
```

导入后按环境替换为测试或生产 API 地址即可。项目的 `HTTPBearer` 鉴权定义会随 OpenAPI 一起导入；登录后把返回的 access token 配置到 Apifox 环境变量或全局前置脚本中。

该文件覆盖 FastAPI 总入口聚合的 HTTP API，包括平台 API、Agent、商城、ERP、客服、Webhook、内部 API 和健康检查。WebSocket 路由不属于 OpenAPI HTTP schema，需要在 Apifox 中单独配置。

导出器会按 FastAPI 实际路由匹配顺序处理重复的 `path + method`。当前项目发现 `/v1/platform/tenants` 存在重复 GET 路由，因此导出文件保留运行时先匹配的版本，并在 `x-map-runtime-route-collisions` 中记录冲突，避免后注册路由覆盖 Apifox 中的接口定义。

## 重新导出

在仓库根目录执行：

```bash
python backend/scripts/export_apifox_openapi.py
```

如果使用 Docker，直接在 API 容器中执行同一个脚本即可。也可以通过 `APIFOX_API_SERVER` 临时覆盖导出文件中的 server：

```bash
APIFOX_API_SERVER=https://api.example.com \
python backend/scripts/export_apifox_openapi.py
```
