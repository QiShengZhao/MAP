# Phase 4D：ERP 工作台纵切计划与验收

日期：2026-09-02 · 状态：**PARTIAL：代码与静态门禁通过；真实 ERP 登录会话待验**

## 范围与现状审计

本批次只改 `MAPstore/webfront/apps/erp/src/**` 与本文件。审计确认：ERP 现有页面通过 React Router 访问，真实接口封装在 `src/api.ts`，技术路径兼容 `/v1/erp/*`；首页已使用 `statsOverview`、`commerceOverview`、`opsHealth`、`channelConnections`、`statsTrend`。旧入口包括供应商、采购、采集、搬家、刊登、商品、库存、承运商、履约、履约规则、CRM、客服、Agent 工作流、商城订单、售后、优惠券、网站、结算和渠道等路径，其中多项通过 `?tab=` 重定向到现有聚合页。

本地证据：`node src/lib/phase4d-verify.mjs` 通过 46 项契约，ERP `npm run typecheck` 与 `npm run build` 通过；由于没有授权的真实 ERP 登录会话，运行时权限、命令面板交互和首页真实 API 状态仍待会话验收。

当前主要缺口：导航为五类，缺少商品/增长/自动化的清晰域边界；没有键盘优先的全局搜索；首页把未返回的值显示为 0，且错误、空结果、数据生成时间不够明确。

## Tests First / 验收先行

先定义可运行门禁，再实现 UI：

1. `src/lib/phase4d-verify.mjs` 检查六域、旧路由注册与兼容映射、feature flag、权限过滤、命令面板绑定，以及首页失败/空/新鲜度状态。
2. `npm run typecheck` 必须通过。
3. `npm run build` 必须通过。
4. `node src/lib/phase4d-verify.mjs` 必须输出 `Phase 4D verification passed`。

验收证据应记录上述命令的退出码与输出；浏览器验收重点覆盖：`/`、一个旧 tab 深链、无权限角色看到的导航、`⌘/Ctrl+K`、API 失败、API 空结果和过期/无生成时间提示。

## 交付设计

### 六域信息架构

展示层按经营、商品、履约、客户、增长、自动化分组；路由字符串与服务端权限字符串不改。履约相关旧路由与 PDA 路由由 App 中明确的 `RoleRoute permission="erp.fulfillment"` 分组保护，库存完整性由 `erp.inventory` 分组保护，避免落入采购入口的粗粒度 guard。每个导航项登记 API 方法与 `ready/partial` 状态，便于后续迁移时核对“入口没有消失”。

### 旧路由兼容

保留 App 中的显式 route 与 tab redirect，并在 `ERP_LEGACY_ROUTE_COMPAT` 建立可审计的别名契约。深链继续使用既有 query tab，不要求用户更改书签；工作流/运行详情等参数路由继续由原页面处理。

### 权限与命令面板

命令面板只消费当前会话经 `canAccessErpPermission` 过滤后的导航项，支持搜索路由、页面标题和已登记动作/API 名称；选择结果只做已有页面导航。前端 role→permission 映射和 `RoleRoute` 只是粗粒度入口过滤，不是安全边界；所有数据与动作继续由服务端 endpoint authorization 最终鉴权。面板支持 `⌘/Ctrl+K`、上下键、Enter、Escape，并有无结果状态。

### 经营首页纵切

首页从真实 ERP API 读取 KPI、渠道、健康检查和趋势。异常区优先展示非零 Outbox、审批、逾期采购、连接器跟进、刊登/采集失败与低库存，并链接到已有页面。请求中、失败、空返回分别使用标准状态；API 未返回的数据用破折号，不用 0 冒充。健康检查的 `generated_at` 优先作为服务端证据，缺少时明确提示服务端未返回生成时间，并展示客户端收到时间。

### 保存视图与列表/详情契约

`src/lib/viewContract.ts` 提供 scope、过滤器、列、排序、列表/详情模式和安全解析的基础契约；本批次不声称所有业务列表已经迁移，后续按域逐页接入。

## Feature flag、回滚与失败场景

- `VITE_ERP_PHASE4D_WORKSPACE=0` 回滚六域分组并隐藏命令面板入口；旧技术路由、权限和页面保持可用。
- API 401/403 仍由共享 ApiClient 与服务端处理；导航仅收窄入口，不做权限升级。
- API 5xx、网络错误：页面显示失败状态和错误文案，不将数据默认为 0；重试沿用 React Query 配置或页面既有重试路径。
- API 200 空集合：显示“API 返回暂无数据”，不使用 mock。
- API 没有时间戳：明确“服务端未返回生成时间”，不推断实时性。
- 未迁移页面：继续以旧页面/聚合页承载，compat map 保留，避免重组导致能力消失。

## 验收证据与门禁结论

合并前必须同时提供：类型检查、生产构建、Phase 4D verification 输出；静态检查确认所有旧 alias 在 App 与 compat map 中；权限检查确认命令结果集来自角色过滤后的集合。任一门禁失败则结论为“未通过”，不得以 mock 数据或删除旧路由规避失败。

## 未完成项与后续建议

本批次不迁移每个业务页的内部列表/详情交互、不新增后端全局实体搜索接口、不改变服务端权限矩阵；建议下一批次按商品→履约→客户推进列表/详情契约，补充真实后端 generated_at/数据血缘和端到端浏览器场景。
