# T03 ERP buyer 移动预览 P1 修复

## 范围

本记录只覆盖桌面 ERP 店铺装修器内的 buyer Shopfront `390px` 预览。ERP 产品仍是桌面网页版；390px 是买家商城预览尺寸，不是 ERP 手机版。Shopfront、后端、migration、security 和其他 T03 Shopfront P1 均不在本次改动范围。

## 根因

真实 ERP preview API 的 `POST /v1/erp/storefront/pages/{page_id}/preview` 返回 `200` 只代表 preview token/frame URL 已创建。原编辑器立即挂载 HTML iframe，没有先确认同一 token 的真实 `data_url` 快照可读，也没有根据 frame 内共享渲染器的 ready 标记收敛状态。于是 frame shell 可以渲染出 Shopfront 导航，但快照查询异常或停滞时一直显示 `Loading storefront preview...`，编辑器没有自己的失败出口；旧验收也只确认 iframe 存在，没有断言 snapshot GET、失败态和切页清理。

## 最小修复

- ERP 预览 mutation 在设置 iframe 前读取真实 `data_url`，读取失败直接 fail-closed，不挂载旧内容。
- iframe 的 key 绑定 `page_id + preview_id + device`，切页、切换 buyer 桌面/移动尺寸或新 token 不复用旧 frame。
- ERP 优先通过同源 `[data-storefront-preview]` ready 标记，并兼容当前真实已编译 bundle 的 `main + loading 文案消失` 渲染条件；再结合 frame `load/error` 和 10 秒超时管理 loading/ready/error；错误态显示明确文本和重新加载按钮。
- preview 清除、切页、内容变更和组件卸载均清理定时器，避免旧异步结果污染新页面。

## 验收

专属契约检查：`npm run verify:storefront-preview --workspace=@map/erp`。

真实验收脚本：`MAPstore/webfront/apps/erp/src/storefront/storefront-preview-reliability.playwright.cjs`。使用隔离 SQLite/真实 ASGI API、ERP Vite 和系统 Chrome Playwright，不使用 mock 或 `route.fulfill`，不部署、不扣款。脚本必须生成新的 `/private/tmp/map-t03-erp-preview-*.json`，并记录：

- 真实 preview `POST 200`、HTML frame `GET 200`、snapshot `GET 200` 及 buyer 内容渲染；
- 真实撤回 preview 后的 fail-closed 错态和重试入口；
- editor reload 和真实切页不会遗留 iframe 或永久 loading；
- ERP 桌面页与 preview frame 无 unexpected console/page error。

旧 P1 证据：`/private/tmp/map-t03-visual-qa-first/t08/erp-desktop-with-buyer-mobile-preview-1440.png`。修复后的新证据以实际脚本生成结果为准；本地隔离证据不代表生产部署或生产验收。

## 最终结果

- `npm run verify:storefront-preview --workspace=@map/erp`：通过。
- `npm run typecheck --workspace=@map/erp`：通过。
- 真实 Chrome Playwright：`7/7` 通过，证据 `/private/tmp/map-t03-erp-preview-fix-final-20260911.json`。
- 正常成功路径无 unexpected console/page error；撤回场景产生的真实 frame `404` 与浏览器 CSP 资源信号已单列为预期失败，未把它们伪装成成功。
- 未修改 Shopfront、后端、migration、security；未部署、未扣款、未使用 mock 或 `route.fulfill`。
