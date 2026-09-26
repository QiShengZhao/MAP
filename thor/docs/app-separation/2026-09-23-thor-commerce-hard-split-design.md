# Thor / Commerce 完全拆分设计（已批准，实施中）

日期：2026-09-23。状态：用户以“全部迁移”批准此设计并要求在当前 `main` 实施；**设计获批不等于全部实施或部署完成**。

## 1. 决策与交付边界

用户确认“全拆开”：不设中性共享源码包，不共用身份/会话权威；Thor 与 Commerce 各自拥有源码、数据库、迁移、镜像、前端产物、测试和部署。两者需要合作时通过经过认证、可版本化的服务接口或事件通信；一个应用的镜像不得复制另一个应用的 Python 包。仓库可以保留仅用于联合启动的根级 `docker-compose.yml`，但两个独立应用不得依赖它才能启动。

这与“只移动目录”不同。当前 Commerce 仍导入 `thor_platform` 和 `thor`、Shop 栈运行 `thor.platform.main`、Thor 迁移加载 Commerce ORM。以上均属于必须清零的跨界依赖。当前 Thor 聊天前端与 `/v1/messages` 的 `application_id` 契约不一致、Vite 仍向旧 `backend/` 输出，也属于迁移验收要发现并纠正的缺口；前端 Agent 拓扑完整产品能力不因本次拆分被冒称完成。

不采用两种简化方案：①把 `thor_platform/` 原样挪入 `thor/` 而让 Commerce 继续导入它；②以第三个 `shared_runtime/` 承载双方代码。前者只改路径，后者违背已确认的应用边界。

## 2. 目标目录与依赖方向

| 所有者 | 目标位置 | 内容 |
|---|---|---|
| Thor | `thor/platform_core/` | Thor 自己的配置、数据库绑定、Redis、对象存储、Nacos 和观测组件；只包含 Thor 配置与表归属。 |
| Thor | `thor/domain/`, `thor/api/`, `thor/platform/`, `thor/execution/`, `thor/webfront/`, `thor/deploy/`, `thor/tests/` | Agent/数据中台业务、Thor API 与身份、前端、部署和测试。 |
| Commerce | `MAPstore/core/` | Commerce 自己的配置、数据库绑定、Redis、对象存储、服务通信和观测组件；不导入 Thor。 |
| Commerce | `MAPstore/backend/domain/`, `MAPstore/services/`, `MAPstore/webfront/`, `MAPstore/static/`, `MAPstore/deploy/`, `MAPstore/tests/` | 商品、交易、客服、ERP、Commerce 身份/网关、前端、部署和测试。 |

最终删除根级 `thor_platform/`；不保留重导出 shim 或把它安装进两套镜像。`backend/tests/` 按测试所有权迁入两边；真正跨应用的契约断言在双方各自的测试中以同一版本契约验证，不能依靠互相 import 模型。Thor 专属 Compose 与环境模板归入 `thor/deploy/`；Commerce 对应文件归入 `MAPstore/deploy/`。根级全栈 Compose 只编排两套已经可独立构建的应用。

“无交叉源码”由静态 AST 导入扫描、Dockerfile `COPY` 清单和构建后镜像内容扫描共同执行；不能只对字符串 `rg` 为零就放行。例外仅限明确版本化的 HTTP/OpenAPI/事件契约文本，不允许 Python ORM、Settings、DTO 或工具函数相互导入。Thor 的 Commerce 集成 pack 可以保留在 Thor，但必须通过注册应用的 Connector/API 调 Commerce，不能再从 `MAPstore` 导入执行代码；Commerce ERP 中属于 Agent 的实现应迁回 Thor 或换成薄客户端，不能在 Commerce 镜像中内嵌 Agent runtime。

## 3. 身份、会话与授权

Commerce 新增自己拥有的身份 API、身份数据库与会话/撤销存储。Shopfront、ERP、Catalog、Order、Support 使用 Commerce 签发并验证的令牌；令牌 issuer/audience/key/Redis namespace 与 Thor 分离。Thor 保持自己的 `/v1/auth/*` 和 Agent 控制面身份；Commerce 不能借用 Thor 的 JWT 密钥、撤销键或平台用户库。两个应用都使用自己的租户与角色权威，跨应用请求采用单独注册的应用/服务身份与最小权限，不把人的 Shop JWT 当 Thor 内部令牌转发。

现有 Shop 身份数据需一次性迁移到 Commerce 权威库：保留 Commerce 业务外键引用的 user/tenant ID、成员关系、角色、商家归属和禁用状态；只迁移可验证的密码哈希及 OAuth 绑定元数据，不导出明文密码、密钥、活跃 access/refresh token。切换后旧的共用令牌不得同时对两个应用有效；用户需要在 Commerce 重新登录。若某账号无法安全迁移登录凭据，应走受控重置流程，不静默新建可登录账号。迁移清单、行数/引用校验、失败清单及操作审计必须可核对，不把缺失用户伪装成成功。

Commerce 的商家/买家管理入口由 Commerce 身份 API 接管。Thor 平台管理页中混入的 Commerce 商家操作和指标改为经注册连接器/受权 API 获取的外部数据，或从 Thor 页面移除；不得再次用 Thor 的本地 ORM 直接读 Shop 表。两套用户 ID 即使保留相同历史字符串，也不是可跨应用信任的同一身份。

## 4. 网关、数据与事件边界

Commerce 自有网关承接 `/store/*`、`/v1/shop/*`、`/v1/erp/*`、`/v1/support/*`、Commerce `/v1/auth/*`、Commerce 管理入口和静态资产。它的 Compose/K8s 清单不得启动或代理到 `thor.platform.main`。Thor 平台 API 只保留 Thor 自有路由；历史 Shop 代理/管理逻辑退出 Thor 运行镜像。旧公网路径如果必须保持，应由外层反向代理按路径切到新的 Commerce 网关，而非让 Thor 充当 Commerce 代理。

Thor 的 PLATFORM/AGENT_CONTROL 与 Commerce 的 identity/catalog/order/support/ERP 数据库分别归属各自迁移器和凭据。应用运行角色只得到本域库权限；不以共享 `DATABASE_URL` 回退、同一个 SQLAlchemy `Base.metadata` 或跨库会话模拟独立。跨应用数据访问改为：Commerce 显式注册为 Thor Application，配置 Connector/Binding/AccessPolicy；Thor 用受权 API 或有租户/版本/来源信息的事件读取 Commerce 数据。写入要有幂等键、回执与失败对账；结果未知时不能盲目重发。双方 DTO 独立定义，并用契约测试检验兼容版本与错误语义。

当前 `thor/domain/models.py` 中的 `SellerShop`、Commerce 租户属性和其他 Shop 权威字段，应由 Commerce 模型接管。Thor 若需引用，只存外部对象引用和来源/版本，不建立跨应用 ORM 外键。现有数据湖/Doris 管道需改为来源可追溯的 Commerce 数据接入，不让 Thor 包直接访问 Commerce ORM 或数据库凭据。

## 5. 历史迁移与切换策略

已执行的混合 Alembic 历史不可改写成“从未存在”。先固定当前生产/预发的真实 revision、schema、表归属、备份和 restore 演练证据；再按 Thor 与 Commerce 所有者建立各自独立的迁移基线。老的混合版本只作为不可执行的历史审计资料保留，不进入任一新运行镜像，也不要求新环境导入对方 ORM 才能从零建库。新基线必须覆盖空库创建、已运行库接续、幂等重试、错误 revision 拒绝、数据约束和回滚/恢复路径。

身份与 Shop 表的迁移采用预复制、差异校验、短时写入冻结、尾差补齐、原子流量切换、烟测后解冻。冻结前生成可恢复备份并验证恢复。若在解冻前失败，可切回旧入口；一旦新系统已接收写入，不得在没有反向同步和对账的情况下盲目回滚到旧库。老库与旧镜像仅在明确的观察/保留期内留作受控恢复资源，不作为线上隐式 fallback；删除须另行授权。

## 6. 前端与构建边界

Thor 三个前端都只调用 Thor API；Commerce Shopfront 与桌面 ERP 只调用 Commerce API。前端共享包保留各应用内部副本，不新增跨应用 npm 依赖。Thor 聊天发消息必须携带当前已注册且 active 的 `application_id`，并按服务端 Session/Application 作用域处理切换；`waiting_children` 和委派事件至少有准确状态与结果呈现，不能让等待态显示为已完成。完整团队拓扑视图属于后续产品能力，需单独验收。

Vite 构建输出、Docker COPY、静态挂载路径统一在各自应用目录；移除 `backend/app/static/*` 的旧路径。Commerce 的静态资产不再由 Thor 平台镜像携带。生产前必须对构建产物与实际入口做指纹/版本一致性检查，不能以本地 `vite build` 代替浏览器烟测。

## 7. 实施顺序与发布门禁

这是一项跨身份、数据库和部署的程序性拆分，按独立可验证的切片实施，不进行一次性全仓重命名：

1. 建立依赖清单与阻断 CI：跨包 import、Docker COPY、Compose/K8s Thor 上游、混合 ORM/迁移、前端 API 契约均有机器可读门禁和当前基线。
2. 建立两套独立内核及配置：先让现有行为在各自包中等价运行，再去掉 `thor_platform`；Commerce 镜像构建只读取 `MAPstore/`，Thor 镜像只读取 `thor/`。
3. 建立 Commerce 身份与网关：独立签发/撤销、迁移脚本、角色/权限、静态与 API 路由；在隔离环境验证当前买家、商家、客服、ERP 流程。
4. 建立独立数据基线和迁移/备份门禁：拆除 Thor 对 Commerce ORM/库的直接依赖，替换为版本化接口与事件；验证空库与历史库两条路径。
5. 修正并验证两套前端/后端契约、部署清单与 CI；执行完整回归、安全测试、生产样本迁移演练和故障注入。
6. 按发布门禁分别切流、观察、核对，再清理旧跨界代码与配置。未完成切流和真实入口验证，不得报告“全部迁移完成”。

最低验收条件：

- 两套源码的生产 import 图和两套镜像均无对方应用包；任一应用在对方服务关闭时仍可完成自己的登录、核心 API、迁移、健康检查和前端入口。
- Thor 与 Commerce 各自使用独立令牌、密钥/撤销存储、身份库和迁移器；跨应用调用必须走注册与授权的接口，拒绝越权、错租户、错环境和重复写入。
- Thor 发消息→Run→SSE→委派子 Agent→结果与取消的浏览器级链路可重现；Commerce 买家浏览/结算、商家桌面 ERP、客服流程能通过真实服务验收。ERP 不增加手机版产品要求。
- 空库启动、历史库升级、备份恢复、回滚窗口和新写入后对账经过真实 PostgreSQL/Redis/对象存储环境演练；所有失败均 fail closed，无假服务或伪业务数据。
- README、部署文档、环境模板、镜像清单与实际代码一致；生产是否上线单独报告，不能用本机测试替代。

## 8. 风险、待审点与非目标

最大风险是身份迁移造成账号误授权或业务外键断裂、旧混合迁移无法独立回放、代理路由切换导致 Shop 中断、以及拆包后隐式配置/动态 import 遗漏。每个切片需要失败关闭、可观测回执和恢复条件。**待用户审阅的产品影响**：Commerce 旧会话将在切换时失效，用户需重新登录；无法安全搬迁凭据的账号需完成重置。此设计不承诺在当前任务中自动完成真实生产切流，不授权删除历史数据库/备份，也不把完整 A2A 拓扑 UI 作为拆包已完成的事实。
