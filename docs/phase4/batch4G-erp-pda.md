# Phase 4G：ERP 履约 PDA 纵切

日期：2026-09-02 · 状态：**PARTIAL：自动契约、typecheck/build 本地通过；真实设备/扫描会话/RTL/a11y 待验**

## 目标与边界

本批选择「拣货 → 打单批次 → 扫码核验装箱 → 填运单号发货」作为最高价值的移动纵切。实现仅位于 ERP 前端与本计划文档；不新增后端、shopfront、共享包或 README 变更。PDA 页面是现有履约页的窄屏入口，不声称全 ERP 已迁移。

## 现状审计与 authority

现有 `/v1/erp/fulfillment/*` 已提供真实服务端 authority：

- `GET /v1/erp/fulfillment/orders` 返回当前租户已支付、待履约订单（订单号、订单 ID、商品、地址）；
- `GET /v1/erp/carriers` 返回承运商，页面只允许选择服务端返回的 active carrier；
- `POST /v1/erp/fulfillment/batches` 创建打单批次，服务端负责权限、租户、订单状态与库存边界；
- `GET /v1/erp/fulfillment/batches/:id` 返回批次与订单详情；
- `POST /v1/erp/fulfillment/batches/:id/ship` 接收运单号并进入现有可靠发货处理，服务端决定是否接受、排队或拒绝。

PDA 还复用 `GET /v1/erp/fulfillment/batches` 恢复刷新/断网恢复后的未完成批次；`/fulfillment-pda` 与旧 `/fulfillment` 同处明确的 `RoleRoute permission="erp.fulfillment"` 守卫，不扩大深链权限。前端 role→permission 映射和 `RoleRoute` 只是粗粒度入口过滤，服务端 endpoint authorization 才是最终 authority，不可将前端 guard 当作安全边界。

现有页面也保留承运商、批次详情、打印面单、取消批次等旧能力与旧深链。审计结论：无扫码专用后端端点（仅有订单履约端点）；因此 PDA 扫码只匹配服务端已经返回的订单号或订单 ID，不展示 SKU 扫码动作，不把本地核验冒充服务端状态，也不引入第二套 authority。

## Tests First 与契约

先添加并运行 `src/lib/phase4g-verify.mjs`，在页面缺失时应失败。它检查 PDA 路由、真实 API 方法、扫码 Enter 处理、触控最小目标、在线/离线边界、重复扫描反馈、缺少运单号阻断、未完成装箱核验阻断，以及无 mock/假数据与无扫码专用端点声明。实现后运行：

```text
cd MAPstore/webfront/apps/erp
node src/lib/phase4g-verify.mjs
npm run typecheck
npm run build
node src/lib/phase4d-verify.mjs
node src/lib/phase4e-verify.mjs
git -C ../../../../ diff --check -- MAPstore/webfront/apps/erp/src docs/phase4
```

浏览器登录会话可用时，验收 `/logistics?tab=fulfillment` →「打开 PDA 模式」→ 扫描真实订单 → 创建批次 → 扫描批次订单 → 填真实运单号 → 确认发货，并保存 Network/服务端响应与状态变化作为证据。没有登录会话时只能报告上述静态/自动化证据，不能伪造 session 或成功数据。

## 交互与防错契约

- 扫描输入自动获得焦点，扫码枪按 Enter 提交；订单卡也可用键盘/触控选择，主要输入、按钮和返回控件均为 `min-h-[48px]`；
- 扫描只改变本地待提交选择或本地装箱核验集合；不存在的订单、重复扫描均给出 `aria-live` 反馈且不改变服务端状态；
- 批次创建绑定真实 `createBatch`；无 active 承运商、无选择、离线或请求进行中时按钮禁用；失败只显示失败状态，不乐观伪造批次；
- 批次详情继续来自真实 `batchDetail`。只有每个批次订单均被扫码核验且每个订单均有非空运单号时，真实 `shipBatch` 才可提交；离线时所有写入禁用；
- 写入反馈使用真实响应与错误状态。服务端拒绝/网络错误不会被包装为成功；刷新后本地核验集合不恢复为已完成服务端状态，但可从真实批次列表重新打开详情；
- `shipBatch` 返回 `processing` 时保留当前批次与详情上下文并继续轮询，不把排队误报为终态；只有真实非 processing 成功才退出批次详情；
- 页面不缓存或伪造离线业务数据；离线仅保留已在内存中的查询结果，并显式标示可能过期；
- ERP 当前未暴露可确认的 locale/RTL 能力，本批不新增伪 RTL 开关；沿用现有语言方向，后续 i18n/RTL 应单独立项。

## 风险、回滚与未完成项

- 现有 `createBatch` 客户端契约没有幂等键字段；页面通过 pending 锁和禁用按钮降低重复提交，但跨刷新/网络重试的最终幂等仍由后端现有批次 authority 负责，未声称新增保证；
- PDA 扫码目前是订单级，不是 SKU/库位级。没有扫码专用后端端点前，不展示更细粒度动作；
- 本地装箱核验不是审计事件，也不替代后端状态。真正发货仍只通过服务端 `shipBatch`；
- 若回滚，移除 `/fulfillment-pda` 路由、现有履约页 PDA 入口、`FulfillmentPdaPage.tsx` 与本验证脚本即可；不会影响旧 `/logistics?tab=fulfillment` 或其他旧深链。

门禁结论应为：在自动验证、typecheck、build 与真实会话完成前保持 PARTIAL；真实登录会话和真实订单/承运商/发货响应是运行时验收必需证据。
