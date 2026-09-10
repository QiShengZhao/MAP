# Phase 4G · 持续质量地基

日期：2026-09-02 · 状态：**PARTIAL：自动化门禁与 ERP PDA 本地通过；真实设备/RTL/a11y/Web Vitals/登录会话待验** · owner：Luna-A

本质量支线只建立可运行的质量契约，不宣称 4G（或生产发布）完成；ERP PDA
纵切另见 [`batch4G-erp-pda.md`](batch4G-erp-pda.md)。本支线不安装新依赖，不改 README。
执行入口是
`MAPstore/webfront/scripts/verify-phase4g.mjs`。

## 自动化门禁（本轮交付）

`verify:phase4g` 会真实读取仓库源文件与当前构建产物并 fail closed：

- 22 个商城语言文件的存在性、英文基准 key 数、明确的缺 key 回退计数，以及每个
  已翻译 key 的 `{placeholder}` 集合一致性；缺 key 只代表既定英文回退，不伪称
  已完成本地化。
- Arabic/Hebrew 注册、RTL 集合和运行时 `document.documentElement.dir` 契约。
- 共享 token 中 `prefers-reduced-motion`、`:focus-visible`、focus token 和
  `padding/border-inline-*` 逻辑方向规则。
- 关键商城路由 `/`、`/shop`、`/product/:slug`、`/c/:slug`、`/search` 注册，
  `title/description/robots/canonical/OG/JSON-LD` SEO 接线，以及静态 HTML 基线。
- 当前 `MAPstore/static/{store,erp}/assets` 最大 JS/CSS 文件的原始字节预算：
  storefront 450/80 KiB，ERP 550/60 KiB；脚本打印每个产物和实际字节数。该预算
  不等同于 gzip、LCP 或 Web Vitals。
- mock 使用归属与 fail-closed：商城 mock fixture 只能由 `api/client.ts` 引入，
  且必须同时满足 Vite DEV 与显式 `VITE_USE_MOCK=1`；生产接口失败不能静默回退。
- shopfront 质量基线：viewport 允许浏览器缩放且未设置 `user-scalable=no`；商城焦点/标签、响应式断点与横向溢出、reduced-motion、搜索 API 错误的 `error`/`role=alert`/重试语义、比较工作区版本化存储与最多 3 项、Arabic/Hebrew RTL 接线。

两端 package 都提供 `npm run verify:phase4g`，工作区还提供同名根命令；构建后
运行可以得到稳定的资产报告，不依赖字符串“有无”来声称视觉/性能通过。

## 验收命令与边界

在 `MAPstore/webfront` 执行：

```text
npm run verify:phase4g
npm run typecheck
npm run build
```

本轮实测证据（2026-09-02）：`npm run verify:phase4g`、两端 workspace 的
`verify:phase4g`、`npm run build --workspace @map/shopfront` 与共享包独立
ERP 4E 类型接线已收口；最新本地 ERP `npm run typecheck`/`npm run build` 通过。
ERP PDA 的 `node src/lib/phase4g-verify.mjs` 通过 `30 checks`；本支线
`npm run verify:phase4g`、两端 workspace gate 和构建也通过。最近一次可用构建产物
报告为：shopfront 最大 JS `454303 B`、CSS `49293 B`；ERP 最大 JS `493624 B`、
CSS `31715 B`，均在本计划预算内。上述均为静态/本地证据，不替代真实设备与登录会话。

4G shopfront 质量支线复验（2026-09-02）：上述 gate 新增的 shopfront 质量项全部
`PASS`，包括 200% 缩放基线、键盘焦点/标签、reduced-motion、响应式、搜索错误态、
比较持久化/3 项上限和 RTL wiring。当前构建产物为 shopfront 最大 JS `454303 B`、
CSS `49293 B`，仍在 450/80 KiB 原始字节预算内。另有独立契约脚本
`src/lib/compare.contract.mjs` 与 4B discovery contract 可执行通过；这些属于静态
证据，不等同于真实浏览器渲染证明。

自动化通过只证明静态契约和当前产物预算通过。以下仍明确为 **PENDING**，不得
在发布说明中写成已验收：

- a11y：键盘、屏幕阅读器、对比度、焦点顺序和真实辅助技术审计；
- 视觉：LTR/RTL、22 语言长文案、断点和跨浏览器视觉回归；
- 浏览器交互：200% 缩放后的真实布局、Tab 顺序、比较跨刷新持久化、`prefers-reduced-motion`
  媒体设置下的动画行为与真实 API 失败态，仍需真实浏览器/设备运行；静态 gate 不代替这些检查；
- Web Vitals：部署后真实 RUM/Lighthouse、弱网与缓存行为；
- PDA/移动端：真实设备触控、扫描流程、横竖屏和节流网络。

## 回滚与后续

该切片只新增验证脚本和 package 命令；移除 `verify:phase4g` script 不会影响
任何业务路由。发现预算或契约回归时门禁退出码为 1，保留证据并修复源代码后
重跑；不通过时不能用扩大预算、假数据或跳过人工项目来绿灯。
