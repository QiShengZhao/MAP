# Commerce robots.txt 所有权实施计划

> 已批准拆分设计的 Catalog SEO 静态入口切片；Thor 旧静态文件保留至公网切流，不删除当前入口。

**Goal:** Commerce Catalog 自己持有并提供 `/robots.txt`，网关将该路径转给 Catalog，镜像携带自有资产。

**Architecture:** 将现有爬虫规则作为 Commerce 自有静态文件放在 `MAPstore/static/robots.txt`；Catalog SEO 路由提供 GET/HEAD，网关按明确路径转发，Catalog 镜像显式复制文件。旧 Thor 文件仍服务旧入口，不作为 Commerce 运行依赖。

**Tech Stack:** FastAPI、httpx、pytest、Dockerfile。

---

## Task 1：失败契约

- [x] 更新旧 SEO 测试定位 Commerce 资产；新增 Catalog GET/HEAD 与镜像 COPY 测试、网关路由测试。
- [x] 运行测试，确认因 Commerce 资产/路由缺失而失败。

## Task 2：实施及验收

- [x] 用 `apply_patch` 新增 Commerce 自有 robots.txt，Catalog SEO 静态路由，Gateway 转发及 Catalog 镜像 COPY。
- [x] 跑 SEO、Gateway、发布器和边界审计；同步 README 与进展记录，保留未切流说明。
