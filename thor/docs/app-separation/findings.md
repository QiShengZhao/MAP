# Thor / Commerce 拆分：现状发现

## 2026-09-28 六块收口事实

- 独立人类身份仅由 Commerce identity 权威实时验权，未再保留 Thor JWT fallback；默认部署独立 Identity/Redis/DB。
- SellerShop 属 Catalog，Commerce 用户与自营授权属 Identity；Catalog/Order 同事务持久管理审计，网关汇总 scoped owner DTO，故障不返回空成功。
- 注册 Signals/Outcome 有分离凭据、绑定/策略、ERP provenance、持久游标/去重；真实 PostgreSQL16+Redis+HTTP 重启和 Outcome 幂等测试通过。
- asyncpg 无法把带时区绑定有效期写入冻结的 naive DateTime：改 storage boundary UTC 归一化，read 恢复 aware，不修改旧 baseline。
- Review 揭示 MCP store_access、provider callback 误入人工鉴权、Unicode audit limit、ensure-self 唯一冲突及镜像依赖遗漏，已修复。policy/trigger/column ACL/definer/enum 安全门禁已在真实 PG 定向复现并验证修复，也包含在最终完整owner命令，不能只检查对象名字。
- Adoption 的 EXPLAIN 不等于“不执行函数”：IMMUTABLE 和自定义 typinput 可在规划/解析阶段运行。核验只对已验证的冻结期望表达式使用 builtin typed record，installed/catalog SQL 不送 planner，命名 enum 先查 namespace/kind/labels；表达式/类型漂移拒绝数据扫描和证书。真实攻击与合法基线用例最终结果见交付记录。
- Docker PostgreSQL initdb 先启动临时 Unix server；`pg_isready` 未指定 TCP 可提前成功。fixture 必须查真实 TCP 后读取版本，不能把 server closed 当成业务测试失败，也不能跳过这类测试。前端批量 SSR helper 的无用浏览器优化也可能在 close 后写缓存；`configResolved`并行，post钩子不提供完成屏障。测试helper已按Vite8 resolveConfig完成后/环境构造前、Vite5 configureServer/optimizer初始化前禁用，保留caller hooks、SSR加载与清理断言。
- 最终完整owner证据：Thor1786 passed、原SQLite skip1（有默认执行PG16补证据）、源码57.24%；Commerce1170 passed、无skip/deselection、源码40.52%，均exit0。源码40%门禁与engine受保护断言未放宽。
- 发布review发现Thor没有owner锁文件，导致npm ci直接失败；补完整Linux-native/integrity锁文件后干净目录安装/typecheck/route/build通过。CI文本substring会把comment/echo/here-doc当门禁；改为验证无条件可执行命令/工作目录/先后顺序，反例通过，最终静态/CI/purity86通过、前端4/20通过、共享SSR既有组件6通过。Vite5/esbuild开发依赖audit的2漏洞明确记录，未force主版本升级。
- 0 静态边界违规并不证明镜像启动或已发布。Docker Hub token EOF、未提供生产入口和真实历史备份/冻结收据是实际发布阻断；SMTP 缺失 readiness503 保持 fail closed。
- 最新证据见[六块交付记录](2026-09-28-six-block-delivery.md)。以下旧数量、路径与待实现项属于过程快照。

## 已确认要求

- 用户明确要求彻底拆开，不设共享运行包。
- Thor 和 Commerce 各自拥有源码与运行时；交互经服务接口。
- 用户进一步确认账号和会话也完全独立，不维持统一登录。

## 2026-09-28 运行契约核对

- Thor billing 的 Shop Waffo/Stripe callback 原先仍调用 `service_client.order_client` 的 unbound 503 stub；现使用远程 Order owner，仍需独立应用服务身份与公网 provider URL 切流。
- Commerce gateway 原只接 Store/ERP/Shop，不接旧平台管理 facade；现仅恢复明确的 Catalog/Order allowlist，管理身份取 live Commerce identity，平台自营 tenant ID 必须已对账并显式配置。旧 `SellerShop` 管理仍在 Thor Platform DB，Commerce owner 尚未接手，不能代理到错误租户。
- Commerce Order/Support 的内部维护 handler 已存在但旧 Thor scheduler 卸载后无调度；Owner loop 已接入。Catalog automation 中 `run_fx_reprice` 使用静态兜底汇率，不宜自动改价，当前只调度低库存巡检。
- `OutcomeSettler` 无 Resolver 曾把已执行决策写为永久 `confounded`，污染拓扑记忆；缺少应用注册现在保留 pending。真实 Commerce Signals 的有状态 feed 仍在 integration，尚未接入持久应用连接器。
- `PaymentChannel` 顶层类型注解看似未导入，但模块使用延迟注解；Order 主应用导入测试通过，该点不是当前阻断。

## 代码现状

- `thor_platform/` 位于仓库根目录，约 17 个源文件；它同时包含 Thor Agent 与 Commerce 的配置、数据库、观测逻辑。
- `MAPstore/` 中 111 个文件引用 `thor_platform`，另有 59 个 Python 文件直接引用 `thor.*`。
- Commerce 微服务 Dockerfile 从 `thor_platform/`、`thor/` 和 `thor/scripts/` 复制代码；Shop Compose 仍启动 `thor.platform.main:app`。
- `thor/alembic/versions/` 同时包含 Thor 和 Shop 的迁移，部分迁移直接导入 `MAPstore` 模型。
- `backend/tests/` 留有 546 个测试文件，归属未拆分。
- Thor 客户端 Vite 输出路径仍指向旧 `backend/`；发送消息类型不含 `application_id`，而当前后端要求它非空。
- `thor/alembic/env.py` 在 Thor 迁移链中加载了 Commerce ORM；历史版本中亦有直接导入 `MAPstore` 的迁移。
- `docker-compose.shop.yml` 的 `api` 服务仍运行 `thor.platform.main:app`，承担身份和 Shop 网关职责；Shop 服务通过 `PLATFORM_SERVICE_URL` 调它。
- `thor_platform/db_bindings.py` 同时注册 Thor 的 PLATFORM/AGENT_CONTROL 和 Commerce 的 CATALOG/ORDER/SUPPORT/ERP 表；不是单纯移动目录即可拆开。
- `MAPstore/runtime/auth.py` 验证 Thor JWT、查共用 Redis 的撤销标记，并对 ERP/客服等路径调用 Thor 平台身份接口；因此账号拆分需要新 Commerce 身份权威，不只是替换 import。
- `thor/domain/models.py` 同时含 Tenant/User/TenantMember 等身份表与 SellerShop 等 Commerce 表；`thor/platform/api/routes_platform.py` 混合 Agent 平台指标和 Shop 管理聚合。
- `thor/platform/api/routes_store_gateway.py` 把 `/store`、`/v1/shop`、ERP 等请求代理到 Commerce；最终应由 Commerce 自身网关持有。
- Shop K8s 现以 `api.thor.svc.cluster.local` 作为身份代理上游；最终部署必须移除这条运行依赖。
- 根 Run HTTP/WS 将 `settings.ENV` 传给仅接受 `sim/prod` 的注册表，而配置已提供 `THOR_AGENT_ENV=sim`；现有路由测试对解析器打桩并把 `ENV` 改成 `sim`，掩盖真实环境不匹配。
- 本机系统 Python 为 3.9.6，项目需要 3.12；已安装 uv 管理的 Python 3.12，但未建立项目虚拟环境。Thor 前端缺 `node_modules` 和 lockfile。
- 已通过本地环境补足 `.venv` 与 `node_modules`（均未作为源码提交）；Thor 前端仍没有锁文件，构建依赖尚未固定版本。
- Python AST 边界扫描首次基线 788 条违规导入，说明 `thor_platform` 仍是双方共享运行核心，不能因主对话契约修复就视为全拆分完成。
- Docker/专属部署边界扫描有 82 条违规，其中 Commerce 镜像 Dockerfile 明确复制 Thor/`thor_platform` 源码，Thor Platform 镜像 `COPY . .`，Shop Compose/K8s 依赖 Thor 平台 API。还没有构建后镜像扫描。
- Thor 前端 `route-smoke.ts` 原直接导入 ERP 导航；拆出 Commerce 自有烟测后，ERP 多个路由的 `apiMethods` 元数据为空，严格三要素烟测失败。这不是代码拆分本身造成的新缺口，而是原跨应用烟测也会暴露的存量元数据不完整。
- 2026-09-24 核对 ERP 页面所有权：Vite 已把构建输出写入 `MAPstore/static/erp`，`MAPstore/services/shop_erp/main.py` 目前仅挂载 ERP API，Thor `platform/main.py` 仍以直接读取 `MAPstore/static/erp` 提供 `/erp/`，Commerce ERP 镜像也没有复制 ERP 静态产物。先让 ERP 服务拥有页面入口和资产，再由后续 Commerce 网关切换公网路由；不能先删除 Thor 旧入口以免现有 Compose 断路。
- ERP 页面实现由多个子组件组合；`navigation.tsx` 的 11 个非大屏路由 `apiMethods` 均为空，不能仅凭页面文件中的直接 `erpApi(api)` 文本为所有路由填名称。Commerce 路由烟测保持失败，需沿实际组件/API 调用链核对后才能补齐。
- 已沿 `App.tsx` 分组路由→页面容器→默认/子页面核实 `erpApi` 调用：工作台 `statsOverview`、异常 `erpEvents`、商品 `products`、采购 `suppliers`、订单 `shopOrders`、物流 `logisticsShipments`、客户 `crmContacts`、营销 `marketingOverview`、店铺 `erpShopProfile`、分析 `statsOverview`、系统工具 `merchantApiKeys`。这些均是实际页面组件调用，不是推测的服务端方法名；烟测还需验证名字存在于 `erpApi` 对象。
- Commerce 的既有 `platform-commerce.contract.mjs` 仍读取旧根级 `webfront/apps/console/src/navigation.tsx`，会因文件已迁入 Thor 目录而 ENOENT；即使改路径也会重新引入跨应用前端源码依赖。该脚本还硬编码旧的 11 条路由，实际是 12。已改为只校验 Commerce 自有路由与当前 12 条事实。
- Support 模型虽只在 Commerce 包定义，却仍继承 `thor_platform.db_base.Base`；`thor/scripts/split_databases.py`、旧 Alembic 与大量 `backend/tests` 依赖同一 `Base.metadata` 创建/枚举 Commerce 表。因此不能孤立地把 `support_models` 换成新 Base：需先建立 Commerce 自有表注册/基线与测试夹具，再切断旧混合迁移。Support 的专属 schema 发布器不依赖 Thor 源码本身，可先安全移入 Commerce；这一步不证明模型内核独立。
- `thor/platform/infra/service_client.py` 不只是 HTTP 传输：它还含本地 ORM fallback、Thor 身份表访问与共用配置。Commerce 对它及数个 ERP client 的导入不能用复制文件/机械改 import 解决，否则会把 Thor 权威逻辑重新装入 Commerce。后续需拆为 DTO-only、远程 fail-closed 的 Commerce 客户端，并将身份 RPC 换为 Commerce 自有权威。
- Commerce 已建立 DTO-only `MAPstore.runtime.service_client.CommerceServiceClient`，并将 ERP→Order、Catalog→ERP marketing 与 Catalog/Order→ERP storefront 三类客户端迁到 Commerce；使用 `COMMERCE_ORDER_SERVICE_URL` / `COMMERCE_ERP_SERVICE_URL`。HTTP token 目前仍是过渡共享协议。`thor.platform.infra.service_client` 仍有 56 条 Commerce 导入位置，其余类含平台身份/本地 ORM fallback，需逐组按 owner 拆，不得整体复制。
- Storefront DTO regression 已从 `backend/tests/test_erp_storefront_client.py` 迁入 `MAPstore/tests/test_commerce_erp_storefront_client.py`。其余 `backend/tests/` 测试仍包含混合 fixtures，迁移需逐文件判定 Commerce/Thor owner。
- `MAPstore/services/shop_catalog/storefront_api.py` 的店铺装修分类校验曾通过通用 Thor `catalog_client` RPC 回调 Catalog 自己；Catalog Deployment 未配置自服务 `CATALOG_SERVICE_URL`，该路径会 503。现改为通过 Commerce Catalog session 按租户读取激活分类，并从发布/排期入口传递 session；跨租户绑定仍 fail closed。
- Catalog storefront 的自营平台 tenant/SellerShop 读取已改用 Commerce-owned `thor_platform_client` DTO，寻址 `THOR_PLATFORM_SERVICE_URL` 并 fail closed；它只调用 Thor owner 的现有 internal API，不在 Commerce 进程导入或回退 Thor 平台 ORM。Thor client 仍留在该模块的 Order promo-rules 路径及其他 Catalog handler，需逐项迁移；当前配置沿用共享 internal token，尚非独立服务身份。
- Shop SEO 旧测试指向被删除的 `backend/app/static/robots.txt`，实际文件只在 Thor 静态目录；为使 Commerce 入口自有并与 Catalog 镜像一致，需将 Commerce robots 资产放入 `MAPstore/static` 并让 Catalog+网关显式提供，Thor 原文件暂留旧入口。
- 扩大部署回归时，旧测试仍读取迁移前 `thor/deploy/k8s-shop*.yaml`，镜像名断言沿用 `map-shop-*`，同时把未随 Vite 打包的 `MAPstore/webfront/apps/shopfront/acceptance` Python 验收工具当作浏览器源码扫描，导致 7 项失败。测试路径/命名改为当前 Commerce 部署事实，密钥扫描只排除该单一非交付目录，没有跳过前端源码或静态资产。
- Order/ERP 与产品类型发布器原位于 `thor/scripts/`，Commerce 镜像 COPY 前者及 Thor 的 `owned_schema.py`；迁入 `MAPstore/scripts/` 和 `MAPstore/core/` 后，仍通过 `thor_platform.db_base.Base` 与混合 `db_bindings` 读取 Commerce 表元数据。这是所有权迁移，不是独立迁移基线。扩大 storefront schedule 测试还暴露 0193/0196/0205 三处指向已删除 `backend/alembic` 的历史路径，真实历史仍在 `thor/alembic`；测试路径已校正，但长期应按设计拆分迁移基线。
- ERP→Order 售后内部签名模块只有 Commerce 两侧使用，可原样移出 Thor；但其 `INTERNAL_TOKEN` 仍从混合 `thor_platform.config` 读取，独立密钥配置/轮换与共享内核切分仍是后续门禁。退款税台账脚本虽属 Commerce 业务，却在 `thor/scripts/refund_tax_ledger.py` 且通过 `thor_platform.db.session_factory()` 读平台默认库；搬动位置会掩盖数据权威错误，应先改为 Order 自有只读会话/凭据并有完整金额回归。
- 售后签名 nonce 原先仅由 `OrderedDict` 在当前进程去重，但 Shop K8s Order 有两个副本；跨副本重放测试证实清空本地映射后同一签名会被再次接受。现以 Redis 原子条件写和 601 秒 TTL 拒绝重复，Redis 故障拒绝请求。2026-09-25 又把此协议的 HMAC 密钥和重放 Redis URL 独立为 Commerce 专属配置，不回退旧 `INTERNAL_TOKEN`/`REDIS_URL`；但路由仍校验共享 `X-Internal-Token`，其他服务身份、JWT、数据库和运行内核也未独立，不能把这一局部凭据拆分视为全体系拆分。
- 独立复核发现 ERP 直接退款最初没有签名/nonce 门禁，且单独指定的重放 URL 可以误指向共享 Redis 的同一逻辑 DB。现直接退款签名绑定操作人、卖家租户、订单路径和金额；旧平台管理员的直接订单退款内部适配器显式拒绝。重放 URL 拒绝与 `REDIS_URL` 同主机/端口/DB，但这不证明两套生产 ACL 或 Redis 实例已隔离。
- 平台管理员仍可通过 Thor 前台鉴权→Order 的 `/internal/platform-admin/refund-requests/{id}/approve` 等兼容接口作售后决策；Order 内部适配器只看共享服务令牌，未使用 Commerce 独立服务身份。这属于后续 Commerce 身份/跨应用授权切换，不应被本次 ERP→Order 签名切片掩盖或宣称所有退款路径已独立。
- 2026-09-25 下一切片核对：`thor/scripts/refund_tax_ledger.py` 只读订单却调用 `thor_platform.db.session_factory()`，该工厂绑定平台 `DATABASE_URL`，不是 Order 逻辑库。脚本当前按国家单键汇总但每组只保留首行币种，跨币种订单会被直接相加；迁移时须拒绝这种错误汇总或重定义分组，不能仅复制原文件。脚本没有 Compose/K8s 定时入口，属于手工维护工具；迁移后的默认执行不得回退平台 DB，也不能把本地通过等同于真实 PG/只读账号验收。
- 已将上述手工台账移入 `MAPstore/scripts/refund_tax_ledger.py` 并从 Thor 删除旧脚本；查询只从专属 Order 读取 URL 创建连接、在事务内要求 `READ ONLY`，不载入共享 ORM/Base。不同用户名与同一 Order 目标是代码可检查条件，不足以证明 PostgreSQL 角色真的只有 `SELECT` 权限或符合 RLS；这些要在真实数据库另验。文本输出对跨币种全局合计 fail closed，逐单 JSON 保留原始记录。
- 2026-09-25 复核当前最大导入扇出：`thor_platform.db` 183、`thor_platform.config` 136、`thor_platform.db_bindings` 95、`thor.platform.infra.service_client` 56；这些不是四个可机械换名的独立模块。Commerce 的所有 ORM 仍继承共享 `Base`，旧 `thor/alembic` 的 0001 与分库脚本依赖混合 `Base.metadata`；必须先建立 Commerce 模型/迁移基线与测试夹具，不能直接全局替换。`MAPstore/runtime/auth.py` 当前用 Thor JWT 验签、共用 Redis 撤销键，并在 ERP/客服/后台路径调 Thor 平台身份 RPC；Commerce Gateway 虽有独立身份上游配置，当前没有对应身份服务，默认入口也仍是 Thor。故身份切换必须按独立令牌→身份库/迁移→调用方切换→独立部署门禁顺序，不能用空壳路由或兼容 fallback 冒充拆分。
- Commerce 令牌模块现自有，`iss=commerce`/`aud=commerce-api` 严格校验。PyJWT 默认对列表型 audience 采用“包含目标值即通过”的语义，故增加精确 audience 检查，防止同时授权 Thor/Commerce 的多 audience 令牌被接受。密钥重复检查只覆盖当前进程可见的 Thor `JWT_SECRET/JWT_KEYS` 环境值，无法证明未公开的生产密钥或 Nacos 来源不同；真实部署仍须独立密钥权威与验证。
- `thor_platform.db_bindings` 中大量 Commerce 服务引用只取四个逻辑库名常量，值分别是 `catalog/order/support/erp`；这些引用可独立归属而不改变传给现有共享 `thor_platform.db` 路由的值。已按此边界迁移 57 个导入位置并给镜像补 `MAPstore/core/db_bindings.py`。余下 `TABLE_DB`/`tables_of`、`PLATFORM` 与 `thor_platform.db` 仍跨界；下一段必须连会话工厂、RLS 上下文、内部凭据、测试夹具和部署一起审，不可再仅做字符串替换。

## 待验证

- 全部直接与动态导入边界、配置环境变量和测试夹具的真实分布。
- Commerce 独立入口替代 Thor 平台网关所需的路由、身份与会话契约。
- 历史迁移切换的生产数据库回滚与数据一致性策略。
- 用户已选独立账号与会话；需要保留 Commerce 业务引用 ID，并在切换时令旧跨应用令牌退出，不迁移明文凭据或活跃会话。

## 参考位置

- `thor_platform/config.py`, `thor_platform/db.py`, `thor_platform/db_bindings.py`
- `MAPstore/services/Dockerfile.microservice`, `docker-compose.shop.yml`
- `thor/platform/main.py`, `thor/alembic/versions/`, `backend/tests/`
- `thor/webfront/apps/client/src/pages/ChatPage.tsx`, `thor/webfront/apps/client/vite.config.ts`
- `thor/docs/app-separation/2026-09-23-thor-commerce-hard-split-design.md`（已批准、仍在实施的目标方案）
