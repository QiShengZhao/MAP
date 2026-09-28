# Thor / Commerce 彻底拆分：工作计划

## 目标

把 Thor 与 Commerce 拆为各自拥有源码、运行内核、数据模型、迁移、镜像、前端产物和测试的独立应用；跨应用仅通过受控服务接口协作。

## 当前阶段

阶段 4 工程收口：按[六块实施计划](plans/2026-09-28-six-block-completion-plan.md)在当前 main 实施。当前已实现独立 identity/人类验权、Catalog 店铺 authority 与 owner 持久审计、独立服务/注册连接器凭据、durable Signals/Outcome 和显式旧库 adoption；前端管理页面归 Commerce，Thor 不再持有 Commerce authority。当前严格导入/构件门禁均为 0；两套前端生产 build/route-smoke 通过，真实隔离 PostgreSQL16/Redis/HTTP 注册事件闭环已通过。安全 review 发现的 policy/trigger/ACL、表达式/类型规划等绕过已修复并包含在最终完整owner回归。实际镜像构建受 Docker Hub token EOF 阻断，目标历史库与部署入口未提供，因此没有生产切流声明。

最终命令和剩余外部门禁以[交付记录](2026-09-28-six-block-delivery.md)为准。下文保留较早切片计划作为历史；旧 auth 模式、旧违规数量、旧迁移发布入口不代表当前代码。

最终完整owner回归/40%源码覆盖率已通过：Thor1786 passed、1原SQLite skip（有默认执行的真实PG16 counterpart）、57.24%；Commerce1170 passed、0skip、40.52%，两套exit0、无deselection。静态边界/CI/purity86项与前端Thor4/Commerce20项通过，Thor干净锁定安装/typecheck/route/build也通过。尚未满足的是镜像实构、真实历史数据迁移与部署切流，以及目标真实模型/SMTP/provider入口；不以本地fixture替代这些门禁。

## 历史切片计划（下文不是当前待办清单）

## 阶段

1. [完成] 盘点跨目录源码、运行时、迁移、部署、前端构建和测试依赖。
2. [完成] 写出架构规格并自检；用户以“全部迁移”确认继续实施。
3. [进行中] 形成并维护分批、可验证的实施计划。
4. [进行中] 按计划实施迁移、回归、部署验证与文档同步；当前完成部分 Thor 根对话/环境/静态入口、Commerce ERP SPA/网关预览、Catalog/Support/Order/ERP schema 发布器归属、Catalog 搜索/公开目录/类目权限策略、Commerce 内部售后 RPC 签名模块与专属 HMAC/重放 Redis 配置、Catalog 社交/AI 爬虫与 robots 静态入口、Commerce 自有只读退款税务台账 CLI、独立 JWT/身份 API 与邮箱验证码原型、Commerce-owned SMTP、四个逻辑库名归属、四域 DB 会话路由，以及 Commerce 自有设置/Nacos、观测/HTTP contract、安全运行时、共享 DB helper 与对象存储 adapter。Thor/Commerce 的撤销 Redis完全隔离、对象数据复制到独立 bucket、部分共享观测运行时、历史迁移基线、身份消费者/数据迁移、默认网关切流和独立部署仍未完成。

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

当前迁移链子步骤：Thor 活跃 Alembic environment 只加载 Thor Base；Commerce identity 已有独立 Alembic；Catalog/Support/Order/ERP 四个 Commerce owner 现有静态初始 revisions 覆盖 157 张表，并有按域配置的 Alembic env/CLI。迁移预检拒绝非空无版本库、未知 revision、任一常见 schema 对象存在但无 owner 历史的库；对已知 revision 要求 owner 基线表集齐，并以 Alembic metadata diff 检查 ORM 管理的列、类型、默认值、FK 与索引。预检现在复用 Commerce 策略 checker，检查租户 RLS 启用/强制及必要策略、Catalog 搜索/目录/类目策略和 Order/ERP 收据硬化；尚未比较策略表达式与所有角色授权。尚未接入 Compose/K8s 发布 Job；旧数据库 adoption、备份恢复和真实 PostgreSQL 演练仍未完成。接下来按“旧 Commerce DB 完整结构/策略审计与显式 adoption → 部署迁移 Job → Thor 新基线 → 将混合历史隔离出新运行镜像”的顺序处理，保留全部旧 revision，不在没有真实库 revision/备份证据时做危险 stamp 或删改历史。
最新完整严格扫描：跨应用 Python import **439** 条，构件/部署边界 **53** 条；Commerce credential vault、TTL cache、Catalog Signals API、观测/HTTP contract、安全运行时、共享 DB helper、T15 signals、限流、对象存储与 DTO 客户端所有权切片持续推进，严格门禁尚未放行。Commerce 对象存储数据复制与对账切流未完成；Signals 的 Thor 端滚动聚合仍为进程内状态；身份迁移与切流仍待授权和对账。Catalog owner RPC 和 Commerce domain-event Kafka runtime 已使用 Commerce-owned client/config；其他 Thor 内核/服务依赖待迁，真实容器互通、镜像独立构建及生产切流尚未验证。

1. Commerce 自有数据库与 ORM：`MAPstore.core.database` 只接受 Commerce 域 URL，Catalog、Order、Support、ERP 服务及后台任务已切换；Commerce ORM models 已迁至 `MAPstore.core.db_base.Base`，完整 Commerce table ownership registry 已迁至 `MAPstore.core.db_bindings`，Catalog/Support 与 Order/ERP schema runner 和产品类型发布器只读 Commerce metadata/registry。四个业务 owner 已生成静态、独立首版 revisions，覆盖当前归属 157 张表，`commerce_migrate` CLI 仅接受单域 admin URL，拒绝非空未版本化库隐式 adoption，并对已知 revision 校验 owner 表集、Alembic ORM diff、租户 RLS/必要策略、Catalog 搜索策略与 Order/ERP 收据硬化；策略表达式和完整角色授权仍未比较。当前部署仍走 schema-release runner。下一步完成策略表达式/角色授权审计、显式历史接续方案和 PostgreSQL restore 演练，再接入 Compose/K8s migration Job；Thor 旧 Alembic 历史仍含 Commerce 引用，须保留历史且从新运行镜像隔离。测试总控仍含有意的双 metadata 联合 harness，后续要分拆。Commerce identity/revocation 数据及其他传递运行时源码依赖还未拆；Commerce 可执行 T15 signals/outbox runtime 已迁入 `MAPstore.core.t15_signals`，但 Thor 历史实现、迁移和测试仍须完成来源审查/保留决策。Catalog Signals 已改成由 Commerce 内部只读 API 与 Thor Agent worker 解耦，真实网络/凭据和生产负载未验证。`report_subscriptions` 已纠正为 Thor PLATFORM owner，并新增“冻结写入→copy→verify→切换→revoke-source”的显式工具；真实 PG 演练及记录写冻结/回滚仍是切流前门禁。
2. Commerce 独立身份库、登录/刷新/撤销与成员关系权威；`MAPstore.identity` 有独立 Base、6 张身份表、空库 Alembic 初始 revision、独立部署定义与 Commerce 服务验权端点。已补 Commerce 邮箱验证码、独立 SMTP、ERP session/identity、租户创建与 `commerce_admin` claim；前端不复用 Thor `padm`。服务消费者支持 `COMMERCE_AUTH_MODE=commerce`，通过 Commerce JWT 本地验签 + identity `/v1/auth/validate` 实时复核；默认值暂为 `thor`，以保护未迁移账号的现有流量。仍须完成 OAuth、预复制/差异对账、部署 URL/keyring 注入、MCP Agent assertion 服务身份迁移和端到端切流，再移除兼容模式。尚未迁移账号或应用到真实库，不能切流。
3. Thor/Commerce 各自 ORM Base、迁移基线与发布器；真实 PostgreSQL 空库和历史库演练、备份恢复门禁通过后，移除混合 Alembic 依赖。
4. Commerce 默认网关与前端切流、Thor Shop 代理退出；独立镜像构建、上下游关闭测试及浏览器端到端验证。当前 AST 导入违规 19 条、构件/部署违规 0 条，前者严格门禁仍未放行。Commerce-only Compose/K8s 默认网关改为 Commerce-owned，外部身份/Thor 平台服务 URL 必须显式注入；这是配置变更，未真实切流或迁移身份数据。尚须切分旧 Alembic 历史、Thor ERP handler/outbox、独立身份数据及生产验收。

## 错误记录

- `pytest` 命令不存在；系统 `python3 -m pytest` 虽可运行，但 Python 3.9 在导入当前 `datetime | None` 模型时失败。需使用已安装的 Python 3.12 并配套依赖。
- Thor 前端没有 `node_modules` 或 lockfile；直接运行 `npm ... typecheck` 因找不到 `tsc` 退出 127。依赖安装/可复现锁文件需列入首批计划。
- `settings.ENV` 为 `dev/test/staging/production`，注册表仅接受 `sim/prod`；HTTP/WS 根 Run 入口当前传错环境，既有测试 mock 遮蔽此问题。
