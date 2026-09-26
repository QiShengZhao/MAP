# Thor / Commerce 彻底拆分：工作计划

## 目标

把 Thor 与 Commerce 拆为各自拥有源码、运行内核、数据模型、迁移、镜像、前端产物和测试的独立应用；跨应用仅通过受控服务接口协作。

## 当前阶段

阶段 4：用户已要求依照书面规格全部迁移；正在当前 `main` 按切片实施。Thor 主对话契约、桌面 SPA 深链、前端构建、生产环境一致性与生产 K8s 入口已有本地定向验证；Commerce 自有 ERP SPA 和网关预览已建立，但身份与公网切流未完成。跨应用 Python 导入和镜像/部署边界严格门禁仍失败。本文件不代表已完成迁移。

## 阶段

1. [完成] 盘点跨目录源码、运行时、迁移、部署、前端构建和测试依赖。
2. [完成] 写出架构规格并自检；用户以“全部迁移”确认继续实施。
3. [进行中] 形成并维护分批、可验证的实施计划。
4. [进行中] 按计划实施迁移、回归、部署验证与文档同步；当前完成部分 Thor 根对话/环境/静态入口、Commerce ERP SPA/网关预览、Support 与 Order/ERP schema 发布器归属、Commerce 内部售后 RPC 签名模块与专属 HMAC/重放 Redis 配置、Catalog 社交/AI 爬虫与 robots 静态入口、Commerce 自有只读退款税务台账 CLI、独立 JWT 令牌原语及四个逻辑库名归属等切片。旧内部 token、独立运行内核、Commerce 身份库/登录/撤销、迁移基线、公网切流和独立部署仍未完成。

## 已确认决策

- 不建立第三个中性共享代码包。
- Thor 自有文件归入 `thor/`，Commerce 自有文件归入 `MAPstore/`。
- 不允许两套镜像复制或导入对方的应用源码；交互走服务接口。
- 现阶段不得把目录迁移等同于前后端或生产环境已打通。
- Commerce 与 Thor 的账号、会话和令牌也独立；既有 Commerce 用户切换后重新登录，凭据不安全可迁时走重置。

## 待核对重点

- 平台 API 目前兼任 Commerce 网关，如何移出 Thor 运行边界。
- `thor_platform` 混合的配置、DB、观测职责如何各自归属。
- `thor/domain/models.py` 与 Alembic 历史中的跨应用模型和迁移如何安全切分。
- `backend/tests` 的归属和 CI 中的跨应用依赖门禁。
- Shop 与 Thor 拆开后的身份/登录体验：用户已确认完全独立；书面规格需说明现有账号迁移和旧令牌失效。

## 下一关键路径

1. Commerce 自有数据库会话路由与配置：仅接受本域 URL，独立 Redis/内部服务身份与 RLS 上下文；迁移所有服务和测试夹具后再删除共享 `thor_platform.db/config` 依赖。
2. Commerce 独立身份库、登录/刷新/撤销与成员关系权威；完成可审计的旧身份预复制、差异校验和令牌切换后，才让服务使用新 Commerce JWT 原语。
3. Thor/Commerce 各自 ORM Base、迁移基线与发布器；真实 PostgreSQL 空库和历史库演练、备份恢复门禁通过后，移除混合 Alembic 依赖。
4. Commerce 默认网关与前端切流、Thor Shop 代理退出；独立镜像构建、上下游关闭测试及浏览器端到端验证。现有严格门禁尚有 721 条导入与 76 条构件/部署违规，不能放行。

## 错误记录

- `pytest` 命令不存在；系统 `python3 -m pytest` 虽可运行，但 Python 3.9 在导入当前 `datetime | None` 模型时失败。需使用已安装的 Python 3.12 并配套依赖。
- Thor 前端没有 `node_modules` 或 lockfile；直接运行 `npm ... typecheck` 因找不到 `tsc` 退出 127。依赖安装/可复现锁文件需列入首批计划。
- `settings.ENV` 为 `dev/test/staging/production`，注册表仅接受 `sim/prod`；HTTP/WS 根 Run 入口当前传错环境，既有测试 mock 遮蔽此问题。
