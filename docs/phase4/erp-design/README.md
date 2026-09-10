# ERP 桌面工作区优化与验收

日期：2026-09-08。范围：ERP 桌面信息架构、导航、工作区、首页和搜索；不新增 Admin/ERP 手机端。以现有白底、蓝色强调、表格和表单组件为基础，保留实际业务能力与服务端权限。

## 证据范围

本轮先采集并检查六个修改前页面，再以相同 Chrome、1440×1000 视口及隔离测试账号检查修改后页面。测试副本只访问 localhost，列表为空；图表另用明确的合成测试数据检查非空与失败分支。截图不是生产经营数据，也不证明真实订单付款、物流或退款业务已在生产执行。没有使用用户浏览器账号。

## 按工作流程的六项检查

1. **进入工作台**：原版有经营统计和真实错误状态，这是保留的优点；但深色大横幅、技术健康卡和大面积空状态挤压待办。现将待发货、低库存、待上架、运输中置顶；快捷动作按角色显示；异常缺失不算正常；健康和渠道状态折叠。七日趋势保留并修复日期裁切，补充可展开数据表。
   
   [修改前](evidence/01-workbench-before.png) · [修改后](evidence/01-workbench-after.png)

2. **管理商品**：原版 SPU/SKU 资料、库存和筛选能力完整，但平台审核占据商品列表前半屏。现在商品中心统一商品、库存、上架、商品导入；货源采集、库存校验、公共分类和平台审核在二级入口。只有进入审核页签才挂载审核队列。平台管理员审核与商家商品维护仍分权限。
   
   [修改前](evidence/02-products-before.png) · [修改后](evidence/02-products-after.png)

3. **采购与供应**：原版把采集、导入、上架放在供应商旁，跨业务分类增加寻找成本。采购现专注供应商和采购单，批发为低频入口；原采集/导入/上架路径及旧采购页签兼容跳转到商品中心。
   
   [修改前](evidence/03-sourcing-before.png) · [修改后](evidence/03-sourcing-after.png)

4. **处理订单**：保留店铺订单、售后与拆单补发，统一页签样式和页面位置；全平台只读订单放二级入口并明确平台范围。没有把跨商家汇总作为当前店铺可操作订单。
   
   [修改前](evidence/04-orders-before.png) · [修改后](evidence/04-orders-after.png)

5. **发货与物流**：原默认入口是运单监控，贸易单据和仓配路由散落侧栏。现默认打单发货，依次是物流跟踪、贸易单据；承运商、规则和仓配路由归二级入口。保留已有仓库扫描能力，不扩展手机端。前后截图展示同一 `/logistics` 地址，其默认页面改变是本轮有意调整。
   
   [修改前](evidence/05-fulfillment-before.png) · [修改后](evidence/05-fulfillment-after.png)

6. **营销运营**：保留实际活动、优惠券、使用记录能力。统一租户券与自营券编辑器，但 API、缓存、表单和权限按范围隔离；自营券为平台二级功能。删除重复独立站入口不会删除已有业务数据。
   
   [修改前](evidence/06-marketing-before.png) · [修改后](evidence/06-marketing-after.png)

## 整体信息架构

侧栏从 19 个平铺入口减少为 11 个，按日常经营、业务工作区、管理与分析组织。固定展示当前工作空间、支持折叠并记忆状态。客户/客服/会员/通知统一客户工作区；报表进入经营分析；API/Webhook、批量数据迁移和只读数据资产统一系统工具。

每个工作区共用页签元数据、描述、权限和主次层级。全局搜索可直达“商品导入”“贸易单据”等具体功能，不显示内部方法名。兼容旧地址的查询参数和锚点；查询参数不再因重组而丢失。

## 交互与可访问性

- 页签使用 tablist/tab/tabpanel，方向键、Home、End 切换并维护焦点。
- 搜索使用 combobox/listbox，支持方向键、Enter、Escape、Tab 焦点约束和关闭后返回触发按钮。
- 侧栏提供当前页标记，内容跳转链接和可见焦点轮廓；表格区域允许水平滚动。
- 只读角色进入系统工具时仅加载数据资产；直接指定受限页签显示拒绝，不挂载内部组件。平台只读角色不会因此获得租户商品编辑页签。
- 图表同时提供每日数值表；颜色不是唯一信息来源。
- 1440×1000 和 1280×800 桌面检查。未声称完成读屏器审计、所有历史表单的 WCAG 全量验证或移动端验收。

## 可复现检查

```sh
npm --prefix MAPstore/webfront/apps/erp run typecheck
npm --prefix MAPstore/webfront/apps/erp run build
node MAPstore/webfront/apps/erp/src/lib/platform-commerce.contract.mjs
npm --prefix MAPstore/webfront/apps/erp run verify:ecommerce-boundary
# 启动本机 ERP preview 在 4181；PLAYWRIGHT_MODULE 指向已安装 Playwright
npm --prefix MAPstore/webfront/apps/erp run verify:consolidation
```

结果：上述类型检查、构建、两项合同验证及完整浏览器交互测试均通过；相关改动 `git diff --check` 无空白错误。

浏览器脚本验证旧平台地址、旧 Store 订单页签、优惠券缓存范围、工作空间切换失败保留会话、五个受限页签零平台请求、11 个主导航、折叠持久化、页签方向键/历史、旧单据参数与锚点、商品导入旧页签、搜索焦点恢复与陷阱、只读工具权限及平台只读角色。

额外图表与桌面证据：[七日合成数据](evidence/07-trend-fixture.png)、[1280 桌面](evidence/08-products-1280.png)。图表测试覆盖七行可访问数据、异常链接、503 显示未知及浏览器无 JS 异常。

## 发布状态

本轮已随 `support-desk-20260908` 联合发布至云端，发布目录 `/opt/map/releases/support-desk-20260908`。联合发布核验了 25 个 ERP 文件（24 个资源 SHA-256 与 HTML）、7 个深链接、4 个健康入口和 8 个客服匿名鉴权入口。主入口 `index-BD0hc0AS.js`；本轮工作区及首页包含在该构建。验收截图和交互仍是本机隔离环境证据，不冒充生产登录后的操作验证。发布清单见 `../releases/evidence/20260908-support-desk/manifest.json`，完整发布记录由联合发布任务归档。
