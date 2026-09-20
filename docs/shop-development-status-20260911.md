# MAP 商城发布准备事实索引

更新时间：2026-09-12。本文只汇总当前仓库报告以及本机 `/tmp`、`/private/tmp` 中已经列出的验收工件，不新增实现结论。范围是买家 Shopfront（桌面/移动浏览器）、桌面网页版 ERP、店铺装修和商城服务；ERP 没有手机版本，ERP 中的移动画布只是买家 Shopfront 预览。

## 结论先行

- T00-T17 的本地 C/S 开发验收证据索引已收口；`P=0`，未部署生产、未完成生产备份、未进行真实支付扣款/退款或真实物流/税务生产调用。
- 统一前端 v10 门禁为 `67/67`：`62` 个 unit、`2` 个 typecheck、`3` 个 build；`failed=0`、`not_run=0`，完整 stdout/stderr 扫描中 WebSocket、EPERM、dependency re-optimization 和 build 警告均为 `0`。此前 v4/v5 记录保留为历史证据。
- T02 最终真实 Playwright 已完成 `124/124`：Shopfront 1440/390 与 ERP 桌面 1440 全覆盖，`blocked=0`、console errors=0、runtime errors=0，证据路径见下方。
- T03 已完成本地 C/S 收口：移动安全区 `100/100`，最终视觉 polish `45/45`；所有数字均保留对应证据路径，不把营销资产当作商品或经营数据。
- T04 Stripe Checkout URL 校验 `32` 项通过；后端 v5 SQLite/API 为 `280 passed`、隔离 PostgreSQL 为 `18 passed`，合计 `298/298`。
- T00-T17 均已完成本地 C/S 开发验收收口；其中 T03、T12、T15 已由执行中转为已收口。
- 其余已标“已收口”的项目只表示当前代码契约、SQLite/PostgreSQL、隔离真实服务或 Playwright 证据达到各自记录的范围，不表示生产可用或全量商业运营就绪。
- 每条证据路径的存在性以本索引生成前的轻量检查为准，机器可读明细见 [shop-development-evidence-manifest-20260911.json](shop-development-evidence-manifest-20260911.json)。

## 2026-09-12 滚动更新

- 统一前端 v10 已完成 `67/67`：`62 unit + 2 typecheck + 3 build`，`failed=0`、`not_run=0`；报告路径为 `/tmp/map-shop-luna-full-release-final-20260912-v10.json` 及同名 `.log`，WebSocket、EPERM、dependency re-optimization 与 build 警告均为 `0`。v4/v5 报告仅作为历史证据保留。
- 后端 v5 当前事实为 SQLite/API `280 passed`、隔离 PostgreSQL `18 passed`，合计 `298/298`；证据为 `/private/tmp/map-shop-backend-release-final-20260912-v5.json` 及同名 `.log`。T04 Stripe Checkout URL 校验为 `32` 项通过。
- T02 最终真实 Playwright 为 `124/124`；T03 移动安全区为 `100/100`，最终视觉 polish 为 `45/45`，均已完成本地 C/S 收口。
- T10 保留 `0205` 的 operation_key 并发/幂等门；T14 内部售后签名 claim 已完成；T15 已完成 durable outbox/dispatcher、event_digest、租约/重试/dead、敏感错误脱敏与仅 `ERP_DATABASE_URL` 的本地 C/S 收口；T17 唯一 head 为 `0210`、共 `201` revisions、`31/31` 通过、`3/3` dump restore 通过且临时 schema 为 `0`。
- `P=0`。生产入口、正式 provider、生产数据库/备份、物流/税务、监控告警和业务配置仍未授权；未将本地/隔离证据写成生产完成。
- 当前没有执行中的 T00-T17 本地 C/S 开发验收项；历史失败链与缺失工件继续保留，不伪造替代证据。

## 最终本地 C/S 收口（2026-09-12）

- 统一前端 v10：`67/67`（`62 unit + 2 typecheck + 3 build`），`failed=0`、`not_run=0`；证据 `/tmp/map-shop-luna-full-release-final-20260912-v10.json` 及同名 `.log`，WebSocket、EPERM、dependency re-optimization 和 build 警告均为 `0`。
- 后端 v5：SQLite/API `280 passed`、隔离 PostgreSQL `18 passed`，合计 `298/298`；证据 `/private/tmp/map-shop-backend-release-final-20260912-v5.json` 及同名 `.log`。
- T03：移动安全区 `100/100`，证据 `/tmp/map-t03-mobile-safe-area-current-20260912/evidence.json`；最终视觉 polish `45/45`，证据 `/tmp/map-shopfront-demo-polish-playwright-20260912-final/evidence.json`。
- ERP P1/P2：`33/33`，证据 `/tmp/map-erp-p1p2-ui-playwright-20260912/evidence.json`。
- T12：最终 `31/31`，7 项 required coverage 全验证，证据 `/private/tmp/map-t12-landed-cost-real-20260912-final10/evidence.json`。
- T15：真实 PostgreSQL 审计证据 `/tmp/map-t15-erp-audit-persistence-pg-20260912/evidence.json`；最终专项证据 `/private/tmp/map-t15-final-postfix-20260912/evidence.json`；durable outbox/dispatcher、event_digest、租约/重试/dead、敏感错误脱敏、仅 `ERP_DATABASE_URL` 已完成。
- T17：唯一 head `0210`、`201` revisions、`31/31`、`3/3` dump restore、临时 schema `0`；证据 `/private/tmp/map-t17-migration-release-0210-final6-20260912/release-manifest.json`。
- T00-T17 本地 C/S 开发验收均已收口，`P=0`。未部署；未真实扣款或退款；没有生产 provider、监控或备份授权。上述本地/隔离结果绝不表示生产完成。

## 证据等级

| 等级 | 事实含义 | 不代表什么 |
| --- | --- | --- |
| C | 代码契约、组件行为、类型检查、构建或后端测试记录通过 | 不替代真实服务链路 |
| S | 本机隔离的 SQLite/PostgreSQL、真实服务、系统 Chrome Playwright 或构建产物门禁通过；不使用业务 mock/`route.fulfill` | 不代表生产部署、生产 SLA、真实支付、真实物流或真实税务 |
| P | 获授权的生产入口已部署并完成验证 | 当前没有任何 P |

## T00-T17 总矩阵

| 任务 | 当前状态 | C：代码/契约 | S：数据库/真实服务/Playwright | 边界与未完成项 |
| --- | --- | --- | --- | --- |
| T00 基线与发布索引 | 已收口本地证据（C/S） | 统一前端 v10 `67/67`（`62 unit + 2 typecheck + 3 build`），`failed=0`、`not_run=0`，WebSocket/EPERM/re-optimization/build 警告均为 `0`；后端 v5 SQLite/API `280`、隔离 PostgreSQL `18`，总计 `298/298` | 各 T 项最终工件已集中登记 | 只完成本地/隔离证据索引，不是生产放行；P=0 |
| T01 视觉方向 | 已收口（C/S） | 视觉方向、资产台账与页面接入记录齐全 | 选定 editorial multi-category v2；桌面/390px 视觉工件存在 | 未做生产入口视觉评审 |
| T02 设计系统与关键旅程可访问性 | 已收口本轮真实验收（C/S） | 长文本、RTL、44px 触控、焦点、reduced-motion；`ShopfrontStateProviders`、CartDrawer 关闭/Escape/遮罩焦点恢复已落地 | 最终真实 Playwright `124/124`；Shopfront 1440/390 + ERP 桌面 1440；blocked=0、console/runtime errors=0 | ERP 只有桌面网页版；ERP 内 390px 仅为买家 Shopfront 移动预览，不是 ERP mobile |
| T03 视觉资产与 ImageGen 接入 | 已收口本地证据（C/S） | 响应式 AVIF、`srcset/sizes`、资产契约，以及既有搜索/PDP/consent/support/cart drawer/ERP buyer preview 检查均已登记 | 移动安全区 `100/100`；最终视觉 polish `45/45` | 生成图是营销/装修资产，不是商品、评价或经营数据；生产入口未验证 |
| T04 真实数据边界与异常态 | 已收口（C/S） | 内容、评价、店铺集合的 fail-closed、错误可见、无 demo fallback；生产禁止 provider 注入；Stripe 收银台/退款响应字段校验 | Stripe Checkout URL 契约 `32` 项通过；后端整合回归 `152` 项通过 | 未调用真实 provider、未真实支付或退款；测试注入仅限显式 test/dev 并标记 `injected/stub` |
| T05 模块协议与装修渲染一致性 | 已完成收口（C/S） | schema 字段、未知模块保留且不可编辑/删除、买家 fail-closed；相关行为/类型/build 通过 | 模块真实服务 Playwright `31/31`；ERP 桌面与 Shopfront 桌面/390px 证据存在 | 未做生产内容验证；T05 旧矩阵目录缺少 JSON 工件，详见路径审计 |
| T06 商城关键购物路径 | 已收口（C/S） | 精确 SKU/Offer、失效 SKU、报价失败、图片缺失和长标题边界已覆盖 | 首页→搜索/类目→PDP→规格→精确 SKU→购物车真实 Chrome `38/38`，1440/390px | 生产数据、生产入口未验证；无真实扣款 |
| T07 多商家店铺模板 | 已收口（C/S） | 三套受控预设、CMS/slug/分类/政策入口契约通过 | 商家 A/B/C 隔离真实 Chrome `14/14`，另有模板选择/编辑/保存/发布记录 `22/22`，1440/390px | 生产商家内容未验证 |
| T08 装修草稿可靠性 | 已收口（C/S） | 页面级本地恢复、保留本地/加载服务端选择、未知模块保留、409 不覆盖；状态测试 `2/2`，ERP typecheck/build 通过 | 真实 API/Playwright `9` 项，覆盖 GET/PUT、刷新恢复、409、未知配置、ERP 桌面和买家移动预览 | 生产商家草稿与生产发布未验证 |
| T09 商品发现与保存搜索 | 已完成收口（C/S） | 品牌/动态属性服务端过滤、URL/分页/租户与账号归属、幂等保存/改名/删除契约通过 | SQLite 后端 `1 passed`；PostgreSQL 规模终验 `4 passed`；过滤后 `150`、分页两页各 `40`；动态属性索引约 `650.711 ms` 降至 `4.025 ms`，命中 `ix_shop_catalog_product_attr_value`；登录态真实 Chrome `15/15` | 生产搜索容量、日志、真实流量未验证；不以平台总量替代商家数据 |
| T10 发布、预览、历史与恢复 | 已收口（C/S） | snapshot、preview token、publish/schedule 门禁、revision diff、restore 409/审计契约通过；新增数据库 `operation_key` 并发/幂等门，绑定租户、页面、目标 release 和 restore 语义 | operation_key 调度 SQLite `19 passed`、隔离 PostgreSQL `9 passed`；唯一 migration head `0205`，revision scan `6`；另有真实 Playwright `9/9`；ERP 仅桌面，Shopfront 1440/390px 恢复后读取完整旧快照 | 生产缓存/CDN、生产发布和生产回滚未验证 |
| T11 主档与 Offer 治理 | 已收口（C/S） | GTIN、品牌+MPN、人工证据；无 title-only 自动合并；权限、版本冲突、不可变审计通过 | SQLite/API、随机 PostgreSQL、真实 Chrome `11/11`；两商家/精确 SKU 隔离通过 | 生产目录、生产运营权限未验证 |
| T12 目的地、报价、税费与 landed cost | 已收口本地证据（C/S） | landed cost、报价、税费、订单快照与 fail-closed 契约已完成 | 最终 `31/31`，7 项 required coverage 均已验证 | 未接入生产报价/税务 provider，未部署生产 |
| T13 交易、支付状态、履约、退款售后 | 已完成收口（C/S） | 后端 `47 passed`；T16 `2 passed` | 三个 PostgreSQL 专项各 `1 passed`；既有真实浏览器证据已列，未进行真实扣款 | 不声称 provider confirmed、真实扣款、真实退款回执或承运商回调；生产入口未验证 |
| T14 ERP 运营与售后待办 | 已收口本地证据（C/S） | 内部售后 RPC 以签名 claim 作为唯一权威 tenant/operator；body/query 仅作一致性校验；退款/退货批准与拒绝写入不可变审计；批准/拒绝理由持久化；不存在的争议实体未虚构；认证/决策 `17`、退款 `30`、回归 `7` | 两商家桌面 ERP 真实旅程，售后队列/退货闭环记录存在；PostgreSQL `1 passed` | ERP 只支持桌面；生产运营权限和生产数据未验证 |
| T15 活动与经营指标 | 已收口本地证据（C/S） | durable outbox/dispatcher、event_digest、租约/重试/dead、敏感错误脱敏和仅 `ERP_DATABASE_URL` 已完成 | 真实 PostgreSQL 审计与最终专项证据均已登记 | 不代表生产日志、监控告警、真实结算或支付 provider |
| T16 内容导购与订单归因 | 已收口（C/S） | 发布内容、精确 SKU 来源、同意/撤回、失败支付不成功、确认幂等、退款与 GMV 分口径通过 | 内容治理 `16/16`、买家橱窗 `22/22`；consent 故障恢复→明确同意→撤回→内容→SKU→购物车→结账归因真实 Chrome，ERP 仅桌面 | 生产流量、真实付款与生产归因报表未验证；买家明确同意后才采集，撤回立即停止 |
| T17 发布准备安全、性能、迁移 | 已收口本地证据（C/S） | 唯一 migration head `0210`，`201` revisions，统一前端 v10 `67/67` | 最终 `31/31`、`3/3` dump restore、临时 schema `0` | 本地 PostgreSQL 演练不等于生产备份；未部署、未生产回滚、未做生产入口验证；P=0 |

## SQLite / PostgreSQL 与真实服务证据分层

| 范围 | 已记录事实 | 结论边界 |
| --- | --- | --- |
| SQLite/服务级契约 | T05 unknown-module、T08 草稿状态、T09 保存搜索、T13 状态映射以及各批次后端边界测试有通过记录 | 证明代码/隔离数据库路径，不证明生产数据规模 |
| 随机 PostgreSQL | T09 保存搜索/RLS/查询计划、T10 restore 并发、T11 identity audit、T15 transaction facts、T17 migration gate 均有真实本机 PG 记录 | 使用 `127.0.0.1:55439` 等本机隔离库；不连接生产，不代表生产 RLS、备份或容量 |
| 真实服务 Playwright | T02/T03/T05-T16 的记录按任务登记，使用系统 Chrome、真实 API/数据库和隔离服务；禁止业务 mock/`route.fulfill` | S 只证明本次隔离数据和入口；“通过”按每条旅程范围解释 |
| 构建与性能 | 双端 typecheck/build；T17 性能 gate 检查 source map、重复 chunk、JS/CSS/图片预算、LCP、CLS、长任务和 hero 优先级 | 是本地基线，不是生产 SLA、CDN 或真实网络用户指标 |

## 桌面/移动产品边界

- ERP 只有桌面网页版：ERP 路由、运营、装修器和 ERP 验收均不建立手机版本，也不把历史手机 ERP 截图当作支持能力。
- Shopfront 是买家产品，支持桌面和移动浏览器；凡标 `390px` 的证据均属于 Shopfront 买家页面。
- ERP 装修器的移动画布只验证买家 Shopfront 的移动预览，不改变 ERP 的桌面产品边界。
- T17 入口检查为 Shopfront 1440/390px 与 ERP 1440px；没有 ERP mobile release gate。

## 已知失败历史与证据处理

失败记录保留用于说明验收过程和边界，不覆盖最终通过记录，也不自动转成当前代码待办。

- T02 早期统一 ready 策略收集曾有失败记录；最终真实收集已完成 `124/124`，覆盖 Shopfront 1440/390 与 ERP 桌面 1440，`blocked=0`、console/runtime errors=0。最终证据 `/private/tmp/map-t02-key-journeys-a11y-final4-20260911/evidence.json`；早期失败仍保留用于审计，不覆盖最终结果。
- T02 runner 限定复验（2026-09-11）：只修改验收脚本后，用真实隔离 harness、系统 Chrome 和 Shopfront 1440/390、ERP 1440 完成一次收集；最终 `54` 项中 `50` 通过、`4` 失败，`11` 个 route failures，另有 ERP 装修器/活动/售后 `3` 个 blocked。runner 使用真实 URL、`load` 完成与页面 heading/明确状态轮询，移除所有非法 `:visible`，并在 ERP 未离开 `/login` 时停止后续 ERP case；证据 `/tmp/map-t02-runner-fix-real-v4-20260911/evidence.json`。本轮失败如实保留，未修业务组件/CSS、未 mock、未 `route.fulfill`、未部署、未使用 Git。
- T05 旧的 `/private/tmp/map-t05-module-matrix-evidence-final/evidence.json` 和 `...-v2/evidence.json` 未发现；目录和截图存在，实际模块证据以 `/tmp/map-shop-modules-acceptance/evidence.json` 为准。缺失工件按“记录存在但工件未发现”登记。
- T09 早期出现 `set_tenant_context` 导入导致的 PostgreSQL NameError、tuple-IN 绑定失败、根 `/search` 路径/DOM 时序、缺失价格回退及 runner 初始化失败；相关报告和旧目录保留，后续 SQLite/PG/真实 Chrome 最终证据通过。
- T10 早期 release-diff 进程退出 1，后续已取得真实历史/比较/恢复 `9/9`；早期失败不被删除。
- T12 早期整批报价 DOM 等待、ERP 输出目录和退款回执夹具曾失败；后续后端 `14 passed, 1 skipped`、PG `1 passed`、Playwright `12 checks` 已完成，生产 provider 仍未授权。
- T13 曾出现 Chrome SIGABRT、guest lookup 未发出、confirmed/timeout 竞态和阶段性初始化问题；后续后端 `47 passed`、T16 `2 passed`、三个 PG 专项各 `1 passed` 已完成，既有浏览器证据仍不等同真实支付。
- T14 早期只有售后上下文入口、退货列表/审批尚未闭环；后续退货/退款/评价治理证据已补齐，旧边界记录仍保留。
- T17 的 `evidence-first-failure.json`、`second`、`third`、`fourth` 是安全/可观测性早期失败记录；迁移未设置 URL 的负向运行 `gate_passed=false` 是预期 fail-closed，不是放行证据。

## 外部生产依赖：未授权，不是代码待办

以下项目不应伪装成“还差一个代码 patch”。在获得明确授权、凭据和业务配置前，状态均为未授权；工程团队可以继续独立修复和验收不依赖它们的本地路径。

| 依赖 | 当前状态 | 不能据此声称 |
| --- | --- | --- |
| 生产入口、域名、发布权限、账号与租户配置 | 未授权 | 生产部署、生产入口验收、生产 SLA |
| 生产 PostgreSQL owner、RLS 角色、正式备份与恢复窗口 | 未授权 | 生产备份、生产迁移、生产回滚 |
| 正式支付 provider、webhook、商户账户和结算配置 | 未授权 | 真实扣款、provider confirmed、真实退款结算 |
| 正式承运商/物流报价、揽收回调和服务等级 | 未授权 | 真实物流价格、追踪回调、承运商 SLA |
| 正式税务/关税 provider、注册信息、国家政策与 incoterm 业务确认 | 未授权 | 生产税务批准、真实 duty/tax 计算或合规承诺 |
| 生产 CDN、监控、告警、容量与压测入口 | 未授权 | 生产性能、可用性、告警覆盖或容量结论 |
| 价格、运费、交付时效、服务国家、法律文本等业务输入 | 未授权 | 对外商业承诺或正式上线 |

## T02 最终真实 Playwright 验收（2026-09-11）

最终证据为 `/private/tmp/map-t02-key-journeys-a11y-final4-20260911/evidence.json`：共 `124/124` 通过，覆盖 Shopfront 1440/390 与 ERP 桌面 1440；`blocked=0`、console errors=0、runtime errors=0。ERP 仍只有桌面网页版，390px 只属于 Shopfront 买家页面或 ERP 内买家移动预览，不属于 ERP mobile 验收。

## 证据路径审计

状态值只有 `exists`、`missing`、`recorded_but_artifact_not_found`。具体布尔值、证据类型和对应任务见 [机器可读 evidence manifest](shop-development-evidence-manifest-20260911.json)。本次检查未修改任何工件，也未运行全套测试或使用 git。

| 任务 | 代表性证据路径 | 存在性 |
| --- | --- | --- |
| T00 | `/tmp/map-shop-luna-full-47-20260911.json`；`/tmp/map-shop-luna-unit-clean-v5-20260911.json` | exists |
| T01/T03 | `/tmp/map-visual-assets-v2-layout-fix-20260911/evidence.json`；`/private/tmp/map-t03-i18n-filters-final-20260911/evidence.json`；`/private/tmp/map-t03-i18n-filters-pdp-final-20260911/evidence.json`；`/private/tmp/map-t03-consent-ui-final-pass-20260911/evidence.json`；`/private/tmp/map-t03-support-floating-layout-final-20260911/evidence.json`；`/private/tmp/map-t03-cart-drawer-visual-final-20260911/evidence.json`；`/private/tmp/map-t03-erp-preview-fix-final-20260911.json`；`/tmp/map-t03-sparse-discovery-final-20260912` | exists；搜索 38、PDP 72、consent 42、support 40、cart drawer 28、ERP preview 7、低密度搜索 42、首页 74；低密度路径为存在的目录，未声称缺失的 `evidence.json` 或 `screenshots` 子目录存在 |
| T02 | `/private/tmp/map-t02-key-journeys-a11y-final4-20260911/evidence.json`；`/tmp/map-t02-runner-fix-real-v4/evidence.json` | exists；最终 124/124，Shopfront 1440/390 + ERP 桌面 1440，0 blocked/console/runtime；旧路径为历史记录 |
| T04 | `/private/tmp/map-t04-storefront-collection-boundary/evidence.json`；`docs/shop-development-t04-stripe-checkout-url-20260911.md` | exists；Stripe Checkout URL 32；后端整合 152 的证据路径登记在 T00 与机器清单 |
| T05 | `/tmp/map-shop-modules-acceptance/evidence.json`；`/private/tmp/map-t05-module-matrix-evidence-final-v2` | exists |
| T05 旧矩阵 JSON | `/private/tmp/map-t05-module-matrix-evidence-final/evidence.json`；`/private/tmp/map-t05-module-matrix-evidence-final-v2/evidence.json` | 记录存在但工件未发现 |
| T06 | `/tmp/map-t06-complete-vertical-1789126777957/evidence.json` | exists |
| T07 | `/tmp/map-t07-shop-real-browser-final-v17/evidence.json` | exists |
| T08 | `/private/tmp/map-t08-draft-reliability-final-20260911.json` | exists |
| T09 | `/private/tmp/map-t09-pg-final/catalog-scale.json`；`/private/tmp/map-t09-pg-final/saved-search-rls.json`；`/private/tmp/map-t09-saved-search-1789127526340/evidence.json`；`/private/tmp/map-t09-buyer-discovery/evidence.json`；`/private/tmp/map-t09-buyer-discovery-attribute/evidence.json` | exists（规模终验 4 passed；索引约 650.711 ms -> 4.025 ms） |
| T10 | `/private/tmp/map-t10-release-history-20260911/evidence.json`；`/private/tmp/map-t10-storefront-publish-gate/evidence.json`；`docs/shop-development-t10-scheduling-idempotency-20260911.md` | exists；operation_key 并发门 SQLite 19、PG 9；唯一 migration head 0205、revision scan 6 |
| T11 | `/private/tmp/map-t11-identity-links-1789126447608/evidence.json`；`/private/tmp/map-t11-identity-links-pg/report.json` | exists |
| T12 | `docs/shop-t12-postfix-risk-review-20260912.md`；`/private/tmp/map-t12-landed-cost-real-20260912-final10/evidence.json` | exists；最终真实 Playwright `31/31`，7 项 required coverage 全验证；显式非生产 provider，`charged=false`，未远程支付 |
| T13 | `/private/tmp/map-t13-pending-checkout-real-browser-20260911-v27/evidence.json`；`/private/tmp/map-order-fulfillment-1789122258238/evidence.json` | exists（既有浏览器证据；已完成） |
| T14 | `/private/tmp/map-after-sales-readiness-real/return-closure-final.json` | exists；本地 C/S 已收口，ERP 仅桌面 Web |
| T15 | `/tmp/map-t15-transaction-facts/evidence.json`；`/tmp/map-t15-erp-audit-persistence-pg-20260912/evidence.json`；`/private/tmp/map-t15-final-postfix-20260912/evidence.json` | exists；真实 PostgreSQL 审计、durable outbox/dispatcher、event_digest、租约/重试/dead、敏感错误脱敏及 ERP 数据库 URL 边界已收口 |
| T16 | `/tmp/map-t16-content-order-1789126668205/evidence.json` | exists |
| T17 | `/private/tmp/map-t17-observability/evidence.json`；`/private/tmp/map-t17-performance/evidence.json`；`/private/tmp/map-t17-migration-release-0210-final6-20260912/release-manifest.json` | exists；当前唯一 head `0210`、`201` revisions、`31/31`、`3/3` dump restore、临时 schema `0`；旧 `0206` 与缺 URL 记录仅为历史/负向证据 |

### T12 Shopfront postfix real-browser acceptance history and final closeout (2026-09-12)

- Code scope: Shopfront quote identity/fee-state/order-snapshot contract and PDP/checkout metadata. D 本轮未修改 Order/Catalog API、model 或 migration；共享工作树包含后端 T12 migration `0207`（`0206 -> 0207`）及配套实现。Review: `docs/shop-t12-postfix-risk-review-20260912.md`.
- Runner scope: real Playwright at 1440/390, dynamic loopback ports, isolated service harness, system Chrome, strict ports and runner-owned cleanup; no mock, `route.fulfill`, fake provider, payment or deployment.
- Existing real evidence remains `/private/tmp/map-t12-strict-final-20260911-v6`: `24/24` checks, six real quotes, and `not_quoted` fail-closed gates. That evidence does not cover confirmed brokerage or successful order.
- The superseded intermediate runner evidence is `/private/tmp/map-t12-postfix-real-20260912-final/evidence.json`; it recorded `25/25` observed checks but exited non-zero because its fixture could not produce the required success and mutation legs. It is retained only as historical failure evidence.
- Final evidence is `/private/tmp/map-t12-landed-cost-real-20260912-final10/evidence.json`: `31/31` passed and all 7 required coverage items were verified, including confirmed brokerage `0`/non-zero, successful checkout with an explicit non-production provider, tax-rule mutation, and bundle mutation. It records `charged=false`; no remote payment occurred.
- Migration 0207 uses ownership markers and refuses downgrade when the marker table is absent; release handling still requires a schema/marker/backup provenance preflight and a fail-closed stop for ambiguous same-name column ownership.
