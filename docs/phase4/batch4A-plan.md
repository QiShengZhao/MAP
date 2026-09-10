> 2026-09-07 产品方向更新：Shop 品牌和首页设计以 `docs/shop-marketplace-reconstruction.md` 为准，本文件中冲突的旧视觉要求已废止。

# Phase 4A · 体验地基（Luna-A）

日期：2026-09-02 · 状态：**本地代码门禁通过；真实环境/跨浏览器验收待完成** · owner：Luna-A

## 0. 范围与现状审计

本批次只负责两端可复用的体验基础，不修改订单、支付、税务、库存、租户或
Agent authority。审计结论：商城与 ERP 已各自有 `components/ui.tsx`，但
仓库根 `webfront/packages/shared` 已有 API/auth/types/UI authority，但当时只有
运行状态 badge、简单空状态与 spinner；两端的空/加载/错误反馈仍各自实现，无法
保证 4A 的七种状态语义一致。商城基础样式 的语义 token 与共享 CSS 入口也尚未
建立。

并行改动边界：保留 shopfront 的 `home.tsx`、`marketplace.css`、Tailwind 配置和
根 `README.md` 既有改动；4A 只追加共享 token 导入与状态接线，不重排这些文件。

## 1. Tests First 与可验收契约

先定义门禁，再实现：

1. `npm run verify:phase4a` 检查共享包入口、语义 token、七种状态、默认关闭
   flag、可访问属性以及两端消费入口。
2. `npm run typecheck` 必须通过两端 TypeScript 契约；该命令不得依赖真实后端或
   本地 mock 数据。
3. `npm run build` 必须产出两端 Vite bundle；构建只验证真实 API wiring，不将
   失败请求转成假数据。

验收对象是可运行代码而非文档：`StatusPanel` 提供 `empty/loading/error/
forbidden/partial/stale/offline`，统一 `role`/`aria-live`，`Spinner` 与
`StatusBadge` 可被两端直接消费；`tokens.css` 提供语义色、焦点环、减弱动效和
逻辑方向友好的 spacing；Tailwind preset 只提供 token 别名。

## 2. 实现与状态语义

| 状态 | 含义 | 允许动作 | 禁止行为 |
|---|---|---|---|
| empty | authority 成功且没有记录 | 引导创建/调整筛选 | 展示示例业务数据 |
| loading | 请求尚未完成 | 等待或取消 | 显示旧数据冒充新数据 |
| error | 请求失败且无可信缓存 | 重试 | 静默吞错/回退 mock |
| forbidden | authority 明确拒绝 | 返回或申请权限 | 猜测权限、隐藏拒绝原因 |
| partial | 部分来源成功 | 查看已知结果/重试缺口 | 声称结果完整 |
| stale | 仅有旧的成功结果 | 刷新并标注时间 | 把旧值当实时值 |
| offline | 浏览器无网络 | 网络恢复自动重试 | 本地随机生成业务值 |

ERP 的 `Loading`/`Empty`/`ErrorBox` 与商城的 `EmptyState` 已接入共享
`StatusPanel`；现有 API 和路由保持不变。共享 `ApiClient` 仍只请求既有路径，
不会建立第二套业务事实。

## 3. Feature flag、灰度与回滚

`MAP_PHASE4A_FOUNDATIONS` 默认关闭；宿主显式设置
`VITE_MAP_PHASE4A_FOUNDATIONS=true` 才启用 商城基础样式 状态 panel 样式，flag
解析接受 `true/1`。关闭时仍保留相同状态值、`role` 和 `aria-live`，只回退到轻量
兼容样式，因此不会改变 API/路由或权限事实。回滚只需发布
`VITE_MAP_PHASE4A_FOUNDATIONS=false` 或移除变量并重新部署，旧路由与旧 API
仍可用。flag 不使用随机数，不保存无版本 localStorage 状态，也不参与权限判定。

## 4. 本轮证据与缺口

验收命令（在 `MAPstore/webfront`）：

```text
npm run verify:phase4a
npm run typecheck
npm run build
```

本文件记录的“代码已落地”不等于真实环境发布；生产灰度、跨浏览器视觉回归、
真实后端 E2E 与 4B/4C/4D 业务 pattern 留给后续批次/根任务门禁。若共享 API
服务未配置，构建可通过但真实请求仍应呈现 error/offline，不得替换为 mock。
